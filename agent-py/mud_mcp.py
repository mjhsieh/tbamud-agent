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
import os
import pathlib
import sys
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib.llm import (  # noqa: E402,F401
    APFEL_SCHEMA_PATH,
    APFEL_SYSTEM_PROMPT,
    ask_apfel_cli,
    ask_openai,
    find_apfel_bin,
    sanitize_for_apfel,
)
from mud_lib.policy import DEFAULT_PERSONALITY  # noqa: E402,F401
from mud_lib.session import (  # noqa: E402,F401
    DEFAULT_LOG_BACKUPS,
    DEFAULT_MAX_LOG_BYTES,
    FAILURE_MARKERS,
    MudSession,
    _EDIBLE_KEYWORDS,
    _find_edible_keyword,
    _get_code_version,
    _reload_if_changed,
)

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "mud_connect",
        "description": "Connect and log into tbaMUD. Call with {} or {\"name\": \"Agy\"}.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Character name (default: Agy)"},
                "password": {"type": "string", "description": "Optional password (defaults to TBAMUD_PASSWORD env var)"},
            },
        },
    },
    {
        "name": "mud_act",
        "description": "Send one tbaMUD command. Example: {\"command\": \"score\"} or {\"command\": \"e\"}.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Single MUD command or macro (e.g. look, score, eq, n/s/e/w/u/d, wait, goto <room>, recover, consider <mob>, kill <mob>, get all corpse, wear all, flee)"},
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
    {
        "name": "mud_autopilot",
        "description": "Delegate N tactical turns to Ollama (gemma4:e2b-mlx default) or local apfel CLI for a specific goal, pausing early if HP drops low or player dies.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Short tactical goal (e.g. 'explore newbie zone and loot corpses')"},
                "turns": {"type": "integer", "description": "Max turns to run (1-15, default: 5)"},
                "stop_hp": {"type": "integer", "description": "Pause early if HP <= stop_hp (default: 8)"},
                "personality": {"type": "string", "description": "Player personality/priorities (default: follow HINT; otherwise explore/fight safe mobs and collect coins)"},
                "hint_only": {"type": "boolean", "description": "Execute deterministic HINT directly when present, calling LLM only when HINT is None (default: false)"},
                "enable_advisor": {"type": "boolean", "description": "Enable strategic advisor course-correction on stalls (default: false)"},
                "api_url": {"type": "string", "description": "Optional Ollama/OpenAI chat endpoint URL (default: http://127.0.0.1:11434/api/chat)"},
                "model": {"type": "string", "description": "Optional model name (default: gemma4:e2b-mlx)"},
                "apfel_cli": {"type": "boolean", "description": "Use local apfel CLI instead of Ollama/OpenAI endpoint (default: false)"},
            },
            "required": ["goal"],
        },
    },
]


def handle_tool_call(session: MudSession, name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Dispatch an MCP tools/call request and return (text, is_error)."""
    try:
        reloaded = _reload_if_changed()
        if reloaded:
            session.log_live(f"[HOT RELOAD] {', '.join(reloaded)}")
        if name == "mud_connect":
            default_pw = os.environ.get("TBAMUD_PASSWORD", "pass1234")
            text = session.connect(
                name=str(args.get("name", "Agy")),
                password=str(args.get("password", default_pw)),
                char_class=str(args.get("char_class", "w")),
                host=str(args.get("host", "127.0.0.1")),
                port=int(args.get("port", 4000)),
                memory_ttl=float(args.get("memory_ttl", 0.0)),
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
        if name == "mud_autopilot":
            text = session.autopilot(
                goal=str(args.get("goal", "explore")),
                turns=int(args.get("turns", 5)),
                stop_hp=int(args.get("stop_hp", 8)),
                personality=str(args.get("personality", "")),
                hint_only=bool(args.get("hint_only", False)),
                enable_advisor=bool(args.get("enable_advisor", False)),
                api_url=str(args["api_url"]) if "api_url" in args else None,
                model=str(args["model"]) if "model" in args else None,
                apfel_cli=bool(args["apfel_cli"]) if "apfel_cli" in args else None,
            )
            return text, False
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
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSION,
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
