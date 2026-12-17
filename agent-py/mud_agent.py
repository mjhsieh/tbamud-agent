#!/usr/bin/env python3
"""Minimal Python MUD agent using `apfel --serve` with persistent map & learning memory."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import socket
import sys
import time
import urllib.error
import urllib.request

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
EXITS_RE = re.compile(r"\[\s*Exits:\s*([^\]]*)\]")

DIR_ALIASES = {
    "n": "n", "north": "n",
    "s": "s", "south": "s",
    "e": "e", "east": "e",
    "w": "w", "west": "w",
    "u": "u", "up": "u",
    "d": "d", "down": "d",
}

SYSTEM_PROMPT = """You are an autonomous player in a classic text MUD (tbaMUD).
Your goal: explore new rooms, gain XP, collect gold coins, and level up.
Respond with a single JSON object and nothing else:
{"thought": "<short reasoning>", "command": "<one valid MUD command>", "note": "<optional short reusable fact to remember, or empty string>"}

Rules:
- Prefer unexplored exits listed in PINNED STATE instead of revisiting the same rooms.
- Good starter commands: look, read sign, score, inventory, n, s, e, w, u, d.
- Before fighting an unfamiliar NPC/monster, use 'consider <target>' or fight clearly weak ones (e.g. 'kill rat').
- After defeating a monster, use 'get all corpse' to loot gold/items.
- If an exit is closed, try 'open <direction>' or pick another exit.
- Never repeat a command listed under 'Avoid repeating here'.
"""


def strip_telnet_iac(data: bytes, state: dict) -> bytes:
    """Remove Telnet IAC (0xFF) negotiation and subnegotiation sequences."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if state["in_sb"]:
            if b == 0xFF and i + 1 < n and data[i + 1] == 0xF0:
                state["in_sb"] = False
                i += 2
            else:
                i += 1
            continue
        if b == 0xFF:
            if i + 1 >= n:
                break
            cmd = data[i + 1]
            if cmd == 0xFA:
                state["in_sb"] = True
                i += 2
            elif 0xFB <= cmd <= 0xFE:
                i += 3
            elif cmd == 0xFF:
                out.append(0xFF)
                i += 2
            else:
                i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


class TelnetClient:
    def __init__(self, host: str, port: int):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.setblocking(False)
        self.iac_state = {"in_sb": False}

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, line: str):
        self.sock.sendall((line + "\r\n").encode("utf-8"))

    def read_turn(self, debounce: float = 0.45, max_wait: float = 4.0) -> str:
        start = time.monotonic()
        last_data = None
        chunks = []

        while True:
            got = False
            while True:
                try:
                    data = self.sock.recv(8192)
                    if not data:
                        break
                    cleaned = strip_telnet_iac(data, self.iac_state)
                    if cleaned:
                        chunks.append(cleaned)
                        got = True
                except BlockingIOError:
                    break

            now = time.monotonic()
            if got:
                last_data = now
            elif chunks and last_data is not None and (now - last_data) >= debounce:
                break

            if (now - start) >= max_wait:
                break
            time.sleep(0.05)

        text = b"".join(chunks).decode("utf-8", errors="replace")
        text = ANSI_RE.sub("", text)
        return text.replace("\r\n", "\n").replace("\r", "")


def parse_room(text: str) -> tuple[str | None, list[str]]:
    """Extract (room_title, exits) from a tbaMUD room block if present."""
    match = EXITS_RE.search(text)
    if not match:
        return None, []

    exits = [e.strip().lower() for e in match.group(1).split() if e.strip()]
    before = text[:match.start()].splitlines()

    # Collect the contiguous room block above [ Exits: ... ], stopping at blank lines,
    # prompts, or welcome/banner lines; the top line of that block is the room title.
    block: list[str] = []
    for line in reversed(before):
        stripped = line.strip()
        if not stripped:
            if block:
                break
            continue
        if ">" in stripped:
            tail = stripped.split(">")[-1].strip()
            if tail:
                block.append(tail)
            break
        if stripped.startswith("Welcome to tbaMUD!") or stripped.startswith("Welcome."):
            break
        block.append(line)

    if not block:
        return None, exits

    block.reverse()
    for idx, line in enumerate(block):
        if not line.startswith("   ") and idx + 1 < len(block) and block[idx + 1].startswith("   "):
            return line.strip(), exits

    return block[0].strip(), exits


class MemoryStore:
    """Persistent long-term map + learned facts stored as JSON."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self.data = {
            "latest_score": "Not checked yet (run 'score' early to check level, XP, and gold).",
            "rooms": {},      # room_name -> {"exits": [...], "neighbors": {dir: room_name}, "failed": [...]}
            "notes": [],      # list of short learned facts
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: loaded[k] for k in self.data if k in loaded})
            except (OSError, json.JSONDecodeError):
                pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")

    def ensure_room(self, room: str, exits: list[str] | None = None):
        rooms = self.data["rooms"]
        entry = rooms.setdefault(room, {"exits": [], "neighbors": {}, "failed": []})
        if exits:
            for ex in exits:
                if ex not in entry["exits"]:
                    entry["exits"].append(ex)

    def record_move(self, from_room: str | None, direction: str, to_room: str):
        if not from_room or from_room == to_room:
            return
        self.ensure_room(from_room)
        self.ensure_room(to_room)
        self.data["rooms"][from_room]["neighbors"][direction] = to_room

    def record_failure(self, room: str | None, command: str):
        if not room:
            return
        self.ensure_room(room)
        failed = self.data["rooms"][room]["failed"]
        if command not in failed:
            failed.append(command)
            if len(failed) > 8:
                del failed[0]

    def add_note(self, note: str):
        clean = " ".join(note.strip().split())
        if not clean or len(clean) < 6:
            return
        notes = self.data["notes"]
        if clean not in notes:
            notes.append(clean[:160])
            if len(notes) > 12:
                del notes[0]

    def next_step_to_unexplored(self, start_room: str) -> tuple[str, str] | None:
        """BFS over mapped neighbors to find (first_dir, target_room) with unexplored exits."""
        rooms = self.data["rooms"]
        if start_room not in rooms:
            return None
        visited = {start_room}
        queue: collections.deque[tuple[str, str | None]] = collections.deque([(start_room, None)])
        while queue:
            room, first_dir = queue.popleft()
            info = rooms.get(room)
            if not info:
                continue
            if room != start_room:
                unexplored = [
                    e for e in info["exits"]
                    if e not in info["neighbors"] and e not in info["failed"]
                ]
                if unexplored:
                    return first_dir or "", room
            for d, dst in sorted(info["neighbors"].items()):
                if dst not in visited and dst in rooms:
                    visited.add(dst)
                    queue.append((dst, first_dir or d))
        return None

    def format_pinned_context(self, current_room: str | None) -> str:
        lines = [
            f"Discovered rooms: {len(self.data['rooms'])}",
            f"Latest Score Snapshot:\n{self.data['latest_score']}",
        ]
        if current_room and current_room in self.data["rooms"]:
            info = self.data["rooms"][current_room]
            exits = info["exits"]
            neighbors = info["neighbors"]
            unexplored = [e for e in exits if e not in neighbors]
            lines.append(f"Current Room: {current_room}")
            if exits:
                lines.append(f"Known Exits: {', '.join(exits)}")
            if unexplored:
                lines.append(f"Unexplored Exits Here: {', '.join(unexplored)}")
            elif (hint := self.next_step_to_unexplored(current_room)) is not None:
                step_dir, target_room = hint
                lines.append(f"Suggested Path to Unexplored Room: go '{step_dir}' (toward {target_room})")
            if neighbors:
                nav = ", ".join(f"{d}->{dst}" for d, dst in sorted(neighbors.items()))
                lines.append(f"Mapped Neighbors: {nav}")
            if info["failed"]:
                lines.append(f"Avoid repeating here: {', '.join(info['failed'])}")
        if self.data["notes"]:
            lines.append("Learned Notes:")
            for n in self.data["notes"][-6:]:
                lines.append(f"- {n}")
        return "\n".join(lines)


def login_tbamud(client: TelnetClient, name: str, password: str, char_class: str) -> str:
    sent_enter_game = False
    for _ in range(25):
        chunk = client.read_turn(debounce=0.5, max_wait=4.0).strip()
        if not chunk:
            continue
        print(f"[SERVER]\n{chunk}\n", flush=True)
        if sent_enter_game:
            return chunk

        reply = None
        is_secret = False
        if "By what name do you wish to be known?" in chunk:
            reply = name
        elif "Did I get that right" in chunk:
            reply = "y"
        elif "Give me a password for" in chunk or "Password:" in chunk:
            reply = password
            is_secret = True
        elif "Please retype password:" in chunk:
            reply = password
            is_secret = True
        elif "What is your sex" in chunk or "What IS your sex" in chunk:
            reply = "m"
        elif "Class:" in chunk:
            reply = char_class
        elif "*** PRESS RETURN:" in chunk:
            reply = ""
        elif "Make your choice:" in chunk:
            reply = "1"
            sent_enter_game = True

        if reply is not None:
            print(f"[LOGIN ->] {'********' if is_secret else reply}", flush=True)
            client.send(reply)

    raise RuntimeError("Exceeded maximum login steps without entering the game.")


def ask_apfel(api_url: str, model: str, user_prompt: str) -> tuple[str, str, str]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.4,
    }
    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            thought = str(obj.get("thought", "")).strip()
            cmd = str(obj.get("command", "")).strip().splitlines()[0].strip()
            note = str(obj.get("note", "")).strip()
            if cmd:
                return thought, cmd, note
        except (json.JSONDecodeError, IndexError):
            pass

    fallback = content.splitlines()[0].strip() if content else "look"
    return "(unparsed response)", fallback or "look", ""


def truncate(text: str, max_chars: int = 450) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...(truncated)"


def main():
    parser = argparse.ArgumentParser(description="Python MUD agent with long-term map & learning memory")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4000)
    parser.add_argument("--name", default="Mudge")
    parser.add_argument("--password", default="botpass1")
    parser.add_argument("--class", dest="char_class", default="w")
    parser.add_argument("--turns", type=int, default=15, help="0 for unlimited")
    parser.add_argument("--window", type=int, default=8)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--api-url", default="http://127.0.0.1:11434/v1/chat/completions")
    parser.add_argument("--model", default="apple-foundationmodel")
    parser.add_argument("--memory", default="", help="Path to JSON memory file")
    args = parser.parse_args()

    mem_path = pathlib.Path(args.memory) if args.memory else (
        pathlib.Path(__file__).resolve().parent / f"memory_{args.name.lower()}.json"
    )
    memory = MemoryStore(mem_path)
    print(f"Connecting to {args.host}:{args.port} as {args.name} (memory={mem_path})...", flush=True)

    client = TelnetClient(args.host, args.port)
    try:
        initial = login_tbamud(client, args.name, args.password, args.char_class)
        current_room, exits = parse_room(initial)
        if current_room:
            memory.ensure_room(current_room, exits)

        history = collections.deque(maxlen=args.window)
        history.append((0, "<enter game>", truncate(initial)))

        turn = 1
        while args.turns == 0 or turn <= args.turns:
            parts = [
                f"=== PINNED STATE (Turn {turn}) ===",
                memory.format_pinned_context(current_room),
                "",
                f"=== RECENT HISTORY (Last {len(history)} turns) ===",
            ]
            for t, cmd, out in history:
                parts.append(f"[Turn {t}] Command: {cmd}\nOutput:\n{out}\n---")
            parts.append("Choose your next single MUD command.")
            prompt = "\n".join(parts)

            try:
                thought, command, note = ask_apfel(args.api_url, args.model, prompt)
            except (urllib.error.URLError, TimeoutError, KeyError) as exc:
                print(f"[AI ERROR turn {turn}] {exc}. Falling back to 'look'.", flush=True)
                thought, command, note = "API fallback", "look", ""

            if note:
                memory.add_note(note)

            print(f"[TURN {turn}] thought: {thought}", flush=True)
            if note:
                print(f"[LEARNED] {note}", flush=True)
            print(f"[TURN {turn} ->] {command}", flush=True)
            client.send(command)

            out = client.read_turn(debounce=0.45, max_wait=3.5).strip()
            if out:
                print(f"[SERVER]\n{out}\n", flush=True)
                cmd_lower = command.lower()
                if cmd_lower.startswith("sc"):
                    memory.data["latest_score"] = truncate(out)

                new_room, new_exits = parse_room(out)
                if new_room:
                    move_dir = DIR_ALIASES.get(cmd_lower)
                    if move_dir:
                        memory.record_move(current_room, move_dir, new_room)
                    current_room = new_room
                    memory.ensure_room(current_room, new_exits)

                if any(err in out for err in ("Alas, you cannot go that way", "You do not see that here", "Huh?!")):
                    memory.record_failure(current_room, command)

            memory.save()
            history.append((turn, command, truncate(out or "(no output)")))
            if args.delay > 0:
                time.sleep(args.delay)
            turn += 1

        print(f"[AGENT] Reached max turns ({args.turns}). Saving and quitting...", flush=True)
        client.send("save")
        client.read_turn(debounce=0.3, max_wait=1.0)
        client.send("quit")
        client.read_turn(debounce=0.3, max_wait=1.0)
    finally:
        memory.save()
        client.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
