#!/usr/bin/env python3
"""Minimal stdlib-only MCP (stdio) server for playing tbaMUD.

Exposes:
- mud_connect: Connect and log into tbaMUD, initializing MemoryStore.
- mud_act: Send a MUD command, update map/memory, log to runs/live.log, and return output.
- mud_map: Inspect the current room, unexplored exits, BFS path hints, and learned notes.
- mud_disconnect: Save character, quit cleanly, and close the Telnet session.
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_agent import (  # noqa: E402
    DIR_ALIASES,
    REVERSE_DIR,
    MemoryStore,
    TelnetClient,
    login_tbamud,
    parse_room,
    parse_score_stats,
    truncate,
)

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"
FAILURE_MARKERS = (
    "Alas, you cannot go that way",
    "You do not see that here",
    "You see nothing special.",
    "They aren't here",
    "Consider killing who?",
    "blocks your way",
    "Huh!",
)

TOOLS = [
    {
        "name": "mud_connect",
        "description": "Connect and log into tbaMUD. Call with {} or {\"name\": \"Agy\"}.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Character name (default: Agy)"},
            },
        },
    },
    {
        "name": "mud_act",
        "description": "Send one tbaMUD command. Example: {\"command\": \"score\"} or {\"command\": \"e\"}.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Single MUD command (e.g. look, score, eq, i, n, s, e, w, u, d, consider <mob>, kill <mob>, get all corpse, wear all, flee)"},
                "note": {"type": "string", "description": "Optional short world fact to remember"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "mud_map",
        "description": "Inspect current room, unexplored exits, BFS path hint, and learned notes. Call with {}.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "mud_disconnect",
        "description": "Save character, quit tbaMUD, and close connection. Call with {}.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


class MudSession:
    """Holds the active Telnet connection, MemoryStore, and live.log writer."""

    def __init__(self, runs_dir: pathlib.Path | None = None):
        self.runs_dir = runs_dir or (HERE / "runs")
        self.live_log = self.runs_dir / "live.log"
        self.client: TelnetClient | None = None
        self.memory: MemoryStore | None = None
        self.current_room: str | None = None
        self.char_name: str = ""

    def log_live(self, text: str) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%H:%M:%S")
        with self.live_log.open("a", encoding="utf-8") as fh:
            for line in text.rstrip("\n").splitlines():
                fh.write(f"[{ts}] {line}\n")
            fh.write("\n")

    def _sync_room_from_text(self, text: str, move_dir: str | None = None) -> None:
        assert self.memory is not None
        new_room, exits = parse_room(text)
        if new_room:
            self.memory.ensure_room(new_room, exits)
            if move_dir and self.current_room and new_room != self.current_room:
                self.memory.record_move(self.current_room, move_dir, new_room)
                rev = REVERSE_DIR.get(move_dir)
                if rev:
                    self.memory.record_move(new_room, rev, self.current_room)
            self.current_room = new_room

    def connect(
        self,
        name: str = "Agy",
        password: str = "pass1234",
        char_class: str = "w",
        host: str = "127.0.0.1",
        port: int = 4000,
        memory_ttl: float = 24.0,
    ) -> str:
        if self.client is not None:
            self.disconnect()

        mem_path = HERE / f"memory_{name.lower()}.json"
        self.memory = MemoryStore(mem_path, ttl_hours=memory_ttl)
        self.char_name = name
        self.log_live(f"=== CONNECTING {name} -> {host}:{port} ===")
        self.client = TelnetClient(host, port)
        try:
            opening = login_tbamud(self.client, name, password, char_class, log_fn=self.log_live)
            if not opening:
                self.client.send("look")
                opening = self.client.read_turn(debounce=0.45, max_wait=3.5).strip()
            self.log_live(f"[OPENING]\n{opening}")
            self._sync_room_from_text(opening)
            self.memory.save()
            return self._format_turn_result(opening)
        except Exception:
            self.close_quietly()
            raise

    def act(self, command: str, note: str = "", debounce: float = 0.45) -> str:
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")

        cmd = command.strip()
        if not cmd:
            raise ValueError("command must not be empty.")

        self.log_live(f"[CMD ->] {cmd}")
        self.client.send(cmd)
        out = self.client.read_turn(debounce=debounce, max_wait=4.5).strip()
        self.log_live(f"[SERVER]\n{out}")

        cmd_lower = cmd.lower()
        move_dir = DIR_ALIASES.get(cmd_lower)
        self._sync_room_from_text(out, move_dir=move_dir)

        if any(err in out for err in FAILURE_MARKERS):
            self.memory.record_failure(self.current_room, cmd)

        if "You have " in out and ("exp," in out or "hit," in out):
            if parse_score_stats(out):
                self.memory.data["latest_score"] = truncate(out)

        if note.strip():
            self.memory.add_note(note)

        self.memory.save()
        return self._format_turn_result(out)

    def map_summary(self) -> str:
        if self.memory is None:
            return "Not connected yet (no active MemoryStore). Call mud_connect first."
        return self.memory.format_pinned_context(self.current_room)

    def disconnect(self) -> str:
        if self.client is None:
            return "Already disconnected."
        try:
            self.client.send("save")
            self.client.read_turn(debounce=0.25, max_wait=1.0)
            self.client.send("quit")
            out = self.client.read_turn(debounce=0.25, max_wait=1.0).strip()
            self.log_live(f"=== DISCONNECTED {self.char_name} ===")
            return out or f"Disconnected {self.char_name}."
        finally:
            self.close_quietly()

    def close_quietly(self) -> None:
        if self.memory is not None:
            self.memory.save()
        if self.client is not None:
            self.client.close()
            self.client = None

    def _format_turn_result(self, server_text: str) -> str:
        assert self.memory is not None
        room_info = self.memory.data["rooms"].get(self.current_room or "", {})
        exits = room_info.get("exits", [])
        neighbors = room_info.get("neighbors", {})
        unexplored = [e for e in exits if e not in neighbors]
        header = (
            f"[STATE] Room: {self.current_room or 'Unknown'} | "
            f"Exits: {','.join(exits) or '-'} | "
            f"Unexplored: {','.join(unexplored) or 'none'} | "
            f"Known rooms: {len(self.memory.data['rooms'])}"
        )
        return f"{header}\n\n{server_text}"


def handle_tool_call(session: MudSession, name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Dispatch an MCP tools/call request and return (text, is_error)."""
    try:
        if name == "mud_connect":
            text = session.connect(
                name=str(args.get("name", "Agy")),
                password=str(args.get("password", "pass1234")),
                char_class=str(args.get("char_class", "w")),
                host=str(args.get("host", "127.0.0.1")),
                port=int(args.get("port", 4000)),
                memory_ttl=float(args.get("memory_ttl", 24.0)),
            )
            return text, False
        if name == "mud_act":
            text = session.act(
                command=str(args.get("command", "")),
                note=str(args.get("note", "")),
                debounce=float(args.get("debounce", 0.45)),
            )
            return text, False
        if name == "mud_map":
            return session.map_summary(), False
        if name == "mud_disconnect":
            return session.disconnect(), False
        return f"Unknown tool: {name}", True
    except Exception as exc:
        return f"Error in {name}: {exc}", True


def handle_request(session: MudSession, req: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 message; return response dict or None for notifications."""
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        client_ver = params.get("protocolVersion", SUPPORTED_PROTOCOL_VERSION)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "tbamud-mcp", "version": "0.1.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") or {}
        text, is_error = handle_tool_call(session, tool_name, tool_args)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": is_error,
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    session = MudSession()
    print("[tbamud-mcp] stdio server started", file=sys.stderr, flush=True)
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err) + "\n")
                sys.stdout.flush()
                continue

            resp = handle_request(session, req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    finally:
        session.close_quietly()
        print("[tbamud-mcp] stdio server stopped", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
