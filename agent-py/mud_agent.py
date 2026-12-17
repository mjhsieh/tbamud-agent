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

REVERSE_DIR = {"n": "s", "s": "n", "e": "w", "w": "e", "u": "d", "d": "u"}

PREFERRED_EXPLORE = {
    "The Temple Of Midgaard [d,e,n,s,w]": "n",
    "The Great Field Of Midgaard [e,n,s,w]": "e",
}

SYSTEM_PROMPT = """You are an autonomous player in a classic text MUD (tbaMUD).
Priority order: XP > HP > Equipment > Coin > Exploration.
Respond with a single JSON object and nothing else:
{"command": "<one valid MUD command>", "thought": "<short reasoning>", "note": "<optional short reusable fact to remember, or empty string>"}

Rules:
- Prefer unexplored exits listed in PINNED STATE instead of revisiting the same rooms.
- Only retreat if the server explicitly warns a zone is too high level, or use 'flee' if HP gets low / combat goes badly.
- Good starter commands: score, eq, i, look, read sign, consider <mob>, kill <mob>, get all corpse, wear all, open <dir>, flee, n, s, e, w, u, d.
- Be curious, not reckless: when you see an interesting object, sign, door, or NPC, inspect/interact with it ('examine <item>', 'read <sign>', 'open <dir>', 'look <target>', 'say hello', 'consider <mob>') rather than attacking unprovoked.
- Hostile mobs & combat: if a mob is hostile (attacks you or acts aggressively) or the room text explicitly tells you to kill it (e.g. "Kill him!"), engage aggressively with 'kill <target>' (use 'flee' only if HP gets critically low). Outside of those, only 'kill <target>' if 'consider <target>' says it is easy/safe.
- After defeating a monster, use 'get all corpse' to loot gold/items, and 'wear all' for gear.
- For "note", leave it "" (empty) on most turns. Only write a short concrete world fact (e.g. "The Reading Room has a teleporter and bulletin board"), never generic strategy advice.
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

    exits = [e.strip("() \t").lower() for e in match.group(1).split() if e.strip("() \t")]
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
    title = block[0].strip()
    desc_idx = 1
    for idx, line in enumerate(block):
        if not line.startswith("   ") and idx + 1 < len(block) and block[idx + 1].startswith("   "):
            title = line.strip()
            desc_idx = idx + 1
            break

    desc_line = " ".join(block[desc_idx].split())[:36] if desc_idx < len(block) else ""
    label = f"{title} | {desc_line}" if desc_line else title
    key = f"{label} [{','.join(sorted(exits))}]" if exits else label
    return key, exits


class MemoryStore:
    """Persistent long-term map + learned facts stored as JSON."""

    def __init__(self, path: pathlib.Path, ttl_hours: float = 24.0):
        self.path = path
        self.ttl_seconds = max(0.0, ttl_hours) * 3600.0
        self.data = {
            "latest_score": "Not checked yet (run 'score' early to check level, XP, and gold).",
            "rooms": {},      # room_name -> {"exits": [...], "neighbors": {dir: room_name}, "failed": [...], "updated_at": float}
            "notes": [],      # list of {"text": str, "updated_at": float}
            "mob_xp": {},     # mob_name -> last_xp (0 means skip)
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: loaded[k] for k in self.data if k in loaded})
                    # Drop legacy room entries keyed without [exits] so multi-room areas stay distinct.
                    if any(info.get("exits") and not k.endswith("]") for k, info in self.data["rooms"].items()):
                        self.data["rooms"] = {}
                    self._normalize_and_prune()
            except (OSError, json.JSONDecodeError):
                pass

    def _normalize_and_prune(self):
        now = time.time()
        cutoff = (now - self.ttl_seconds) if self.ttl_seconds > 0 else None

        # Normalize & prune rooms
        kept_rooms = {}
        for name, info in self.data["rooms"].items():
            if not isinstance(info, dict):
                continue
            ts = float(info.get("updated_at", now))
            if cutoff is not None and ts < cutoff:
                continue
            info.setdefault("exits", [])
            info.setdefault("neighbors", {})
            info.setdefault("failed", [])
            info["updated_at"] = ts
            kept_rooms[name] = info

        for info in kept_rooms.values():
            exits_set = set(info["exits"])
            info["neighbors"] = {
                d: dst for d, dst in info["neighbors"].items()
                if dst in kept_rooms and (not exits_set or d in exits_set)
            }
        self.data["rooms"] = kept_rooms

        # Normalize & prune notes
        kept_notes = []
        for item in self.data["notes"]:
            if isinstance(item, str):
                kept_notes.append({"text": item, "updated_at": now})
            elif isinstance(item, dict) and item.get("text"):
                ts = float(item.get("updated_at", now))
                if cutoff is None or ts >= cutoff:
                    kept_notes.append({"text": str(item["text"]), "updated_at": ts})
        self.data["notes"] = kept_notes

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2) + "\n", encoding="utf-8")

    def ensure_room(self, room: str, exits: list[str] | None = None):
        rooms = self.data["rooms"]
        entry = rooms.setdefault(room, {"exits": [], "neighbors": {}, "failed": [], "updated_at": time.time()})
        entry["updated_at"] = time.time()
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
        lower = clean.lower()
        # Skip generic meta-advice so notes stay concrete world facts.
        if any(p in lower for p in ("prioritize", "pinned state", "unexplored exit", "exploration priority", "non-combat")):
            return
        notes = self.data["notes"]
        now = time.time()
        for existing in notes:
            if existing["text"] == clean:
                existing["updated_at"] = now
                return
        notes.append({"text": clean[:160], "updated_at": now})
        if len(notes) > 12:
            del notes[0]

    def record_mob_xp(self, mob: str, xp: int):
        clean = " ".join(mob.strip().lower().split())
        if clean:
            self.data.setdefault("mob_xp", {})[clean] = int(xp)

    def zero_xp_mobs(self) -> list[str]:
        return sorted(m for m, xp in self.data.get("mob_xp", {}).items() if xp <= 1)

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

    def find_path(self, start_room: str, target_query: str) -> tuple[str, list[str]] | None:
        """BFS over mapped neighbors to find (matched_room, [dirs]) for a room-name query."""
        rooms = self.data["rooms"]
        needle = target_query.strip().lower()
        if not needle or start_room not in rooms:
            return None
        if needle in start_room.lower():
            return start_room, []
        visited = {start_room}
        queue: collections.deque[tuple[str, list[str]]] = collections.deque([(start_room, [])])
        while queue:
            room, path = queue.popleft()
            info = rooms.get(room)
            if not info:
                continue
            for d, dst in sorted(info["neighbors"].items()):
                if dst in visited or dst not in rooms:
                    continue
                next_path = path + [d]
                if needle in dst.lower():
                    return dst, next_path
                visited.add(dst)
                queue.append((dst, next_path))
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
        if (skip := self.zero_xp_mobs()):
            lines.append(f"Skip (0 XP): {', '.join(skip)}")
        if self.data["notes"]:
            lines.append("Learned Notes:")
            for n in self.data["notes"][-6:]:
                text = n["text"] if isinstance(n, dict) else str(n)
                lines.append(f"- {text}")
        return "\n".join(lines)


def login_tbamud(client: TelnetClient, name: str, password: str, char_class: str, log_fn=print) -> str:
    sent_enter_game = False
    for _ in range(25):
        chunk = client.read_turn(debounce=0.5, max_wait=4.0).strip()
        if not chunk:
            continue
        log_fn(f"[SERVER]\n{chunk}\n")
        if sent_enter_game:
            return chunk
        if "Reconnecting." in chunk:
            client.send("look")
            return client.read_turn(debounce=0.45, max_wait=3.5).strip()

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
            log_fn(f"[LOGIN ->] {'********' if is_secret else reply}")
            client.send(reply)

    raise RuntimeError("Exceeded maximum login steps without entering the game.")


def ask_apfel(api_url: str, model: str, user_prompt: str, api_key: str = "") -> tuple[str, str, str]:
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.65,
        "max_tokens": 180,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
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

    cmd_match = re.search(r'"command"\s*:\s*"([^"\n]+)"', content)
    if cmd_match:
        return "(partial json)", cmd_match.group(1).strip(), ""

    fallback = content.splitlines()[0].strip() if content else "look"
    if not fallback or fallback.startswith("{") or len(fallback) > 40:
        fallback = "look"
    return "(unparsed response)", fallback, ""


COMBAT_MARKERS = (
    "fighting for your life",
    "fighting you!",
    "dead! r.i.p.",
    "hits you",
    "pierces you",
    "crushes you",
    "slashes you",
    "tickles you",
    "strikes you",
    "misses you",
    "tries to hit you",
    "you lunge at",
    "you barely",
    "you pierce ",
    "you slash ",
    "you hit the ",
    "you hit a ",
    "you miss ",
    "you try to pierce",
    "you try to slash",
    "you try to hit",
)


def is_in_combat(text: str) -> bool:
    """Return True if server output indicates active combat."""
    lower = text.lower()
    return any(m in lower for m in COMBAT_MARKERS)


def room_needs_llm(text: str, turn: int) -> bool:
    """Return True if the server output has combat, NPCs, items, or it's turn 1."""
    if turn == 1 or is_in_combat(text):
        return True
    match = EXITS_RE.search(text)
    if not match:
        return True
    after = text[match.end():].splitlines()
    for line in after:
        s = line.strip()
        if not s:
            continue
        if re.match(r"^\d+H\s+\d+M\s+\d+V\b", s):
            continue
        # Non-prompt line after [ Exits: ... ] means an NPC, item, or event is present.
        return True
    return False


def choose_navigation_step(memory: MemoryStore, current_room: str | None) -> str:
    """Pick the next exploration move deterministically using MemoryStore + BFS."""
    if not current_room or current_room not in memory.data["rooms"]:
        return "look"
    info = memory.data["rooms"][current_room]
    unexplored = [
        e for e in info["exits"]
        if e not in info["neighbors"] and e not in info["failed"]
    ]
    if unexplored:
        pref = PREFERRED_EXPLORE.get(current_room)
        return pref if pref in unexplored else unexplored[0]
    if (hint := memory.next_step_to_unexplored(current_room)) is not None:
        return hint[0]
    for e in info["exits"]:
        if e not in info["failed"]:
            return e
    return "look"


def parse_score_stats(text: str) -> dict:
    """Extract hp, max_hp, xp, gold, and level from tbaMUD score/prompt output."""
    stats = {}
    hp_m = re.search(r"You have (\d+)\((\d+)\) hit", text)
    if hp_m:
        stats["hp"] = int(hp_m.group(1))
        stats["max_hp"] = int(hp_m.group(2))
    else:
        prompt_m = re.search(r"(\d+)H\s+\d+M\s+\d+V\b", text)
        if prompt_m:
            stats["hp"] = int(prompt_m.group(1))
    xp_m = re.search(r"You have (\d+) exp,\s*(\d+) gold coins", text)
    if xp_m:
        stats["xp"] = int(xp_m.group(1))
        stats["gold"] = int(xp_m.group(2))
    lvl_m = re.search(r"\(level (\d+)\)", text)
    if lvl_m:
        stats["level"] = int(lvl_m.group(1))
    return stats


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
    parser.add_argument("--api-key", default="", help="Optional Bearer API key")
    parser.add_argument("--memory", default="", help="Path to JSON memory file")
    parser.add_argument("--memory-ttl", type=float, default=24.0, help="Expire rooms/notes older than N hours (0 to disable)")
    parser.add_argument("--runs-dir", default="", help="Directory for episode summary JSONL logs")
    parser.add_argument("--no-hybrid", action="store_true", help="Let the LLM decide every turn instead of deterministic transit")
    args = parser.parse_args()

    mem_path = pathlib.Path(args.memory) if args.memory else (
        pathlib.Path(__file__).resolve().parent / f"memory_{args.name.lower()}.json"
    )
    runs_dir = pathlib.Path(args.runs_dir) if args.runs_dir else (
        pathlib.Path(__file__).resolve().parent / "runs"
    )
    memory = MemoryStore(mem_path, ttl_hours=args.memory_ttl)
    print(f"Connecting to {args.host}:{args.port} as {args.name} (memory={mem_path})...", flush=True)

    run_start_ts = time.monotonic()
    start_stats: dict = {}
    final_stats: dict = {}
    kills = 0
    deaths = 0
    llm_calls = 0
    commands_sent = 0
    steps_run = 0
    current_room: str | None = None

    client = TelnetClient(args.host, args.port)
    try:
        initial = login_tbamud(client, args.name, args.password, args.char_class)
        current_room, exits = parse_room(initial)
        if current_room:
            memory.ensure_room(current_room, exits)

        # Query initial score once for accurate episode telemetry.
        client.send("score")
        init_score = client.read_turn(debounce=0.35, max_wait=2.0).strip()
        if init_score:
            memory.data["latest_score"] = truncate(init_score)
            start_stats = parse_score_stats(init_score)
            final_stats = dict(start_stats)
        if current_room:
            start_stats["room"] = current_room
            final_stats["room"] = current_room

        history = collections.deque(maxlen=args.window)
        history.append((0, "<enter game>", truncate(initial)))

        last_output = initial
        turn = 1
        dark_idx = 0
        pending_actions: collections.deque[tuple[str, str]] = collections.deque()
        while args.turns == 0 or turn <= args.turns:
            if "Make your choice:" in last_output:
                print("[RESPAWN ->] 1", flush=True)
                client.send("1")
                respawn_out = client.read_turn(debounce=0.5, max_wait=4.0).strip()
                if respawn_out:
                    print(f"[SERVER]\n{respawn_out}\n", flush=True)
                    new_room, new_exits = parse_room(respawn_out)
                    if new_room:
                        current_room = new_room
                        memory.ensure_room(current_room, new_exits)
                    last_output = respawn_out
                    history.append((turn, "<respawn>", truncate(respawn_out)))
                continue

            if pending_actions:
                command, thought = pending_actions.popleft()
                note = ""
            elif not args.no_hybrid and not room_needs_llm(last_output, turn):
                command = choose_navigation_step(memory, current_room)
                thought = "(hybrid nav: empty room -> next unexplored)"
                note = ""
            else:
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

                llm_calls += 1
                try:
                    thought, command, note = ask_apfel(args.api_url, args.model, prompt, args.api_key)
                except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, json.JSONDecodeError, KeyError) as exc:
                    print(f"[AI ERROR turn {turn}] {exc}. Falling back to 'look'.", flush=True)
                    thought, command, note = "API fallback", "look", ""

            if note:
                memory.add_note(note)

            command = command.replace("<", "").replace(">", "").strip() or "look"
            # Hard guard: never repeat a known-failed command, or (outside combat)
            # loop on 'look' or backtrack into an already-mapped neighbor.
            in_combat = is_in_combat(last_output)
            if current_room and current_room in memory.data["rooms"]:
                room_info = memory.data["rooms"][current_room]
                failed_norm = {f.lower() for f in room_info["failed"]}
                cmd_norm = DIR_ALIASES.get(command.lower(), command.lower())
                last_cmd = history[-1][1].lower() if history else ""
                is_look = cmd_norm == "l" or cmd_norm.startswith("look")
                last_is_look = last_cmd == "l" or last_cmd.startswith("look")
                same_look_repeat = is_look and last_is_look and (
                    cmd_norm == last_cmd or (cmd_norm in ("look", "l") and last_cmd in ("look", "l"))
                )
                repeated_look = (not in_combat) and same_look_repeat
                unexplored = [
                    e for e in room_info["exits"]
                    if e not in room_info["neighbors"] and e not in room_info["failed"]
                ]
                redundant_backtrack = (not in_combat) and bool(unexplored) and (cmd_norm in room_info["neighbors"])
                if command.lower() in failed_norm or cmd_norm in failed_norm or repeated_look or redundant_backtrack:
                    if unexplored:
                        pref = PREFERRED_EXPLORE.get(current_room)
                        command = pref if pref in unexplored else unexplored[0]
                    elif (hint := memory.next_step_to_unexplored(current_room)) is not None:
                        command = hint[0]
                    elif room_info["exits"]:
                        command = room_info["exits"][0]
                    else:
                        command = "look"
                    thought = f"(overrode '{cmd_norm}' -> '{command}')"
            elif current_room is None and not in_combat:
                cmd_norm = DIR_ALIASES.get(command.lower(), command.lower())
                last_cmd = history[-1][1].lower() if history else ""
                is_dark = "It is pitch black" in last_output
                if (is_dark and (cmd_norm == "l" or cmd_norm.startswith("look"))) or (
                    cmd_norm in ("look", "l") and last_cmd in ("look", "l")
                ):
                    recent_failed = {
                        DIR_ALIASES.get(c.lower(), c.lower())
                        for _, c, o in history
                        if "Alas, you cannot go that way" in o
                    }
                    dirs = ("n", "e", "s", "w", "u", "d")
                    for offset in range(len(dirs)):
                        d = dirs[(dark_idx + offset) % len(dirs)]
                        if d not in recent_failed:
                            dark_idx = (dark_idx + offset + 1) % len(dirs)
                            command = d
                            thought = f"(dark room search -> '{d}')"
                            break

            print(f"[TURN {turn}] thought: {thought}", flush=True)
            if note:
                print(f"[LEARNED] {note}", flush=True)
            print(f"[TURN {turn} ->] {command}", flush=True)
            client.send(command)
            commands_sent += 1
            steps_run = turn

            out = client.read_turn(debounce=0.45, max_wait=3.5).strip()
            if out:
                print(f"[SERVER]\n{out}\n", flush=True)
                cmd_lower = command.lower()
                final_stats.update(parse_score_stats(out))
                if cmd_lower.startswith("sc"):
                    memory.data["latest_score"] = truncate(out)

                new_room, new_exits = parse_room(out)
                if new_room:
                    move_dir = DIR_ALIASES.get(cmd_lower)
                    if move_dir:
                        memory.record_move(current_room, move_dir, new_room)
                    current_room = new_room
                    final_stats["room"] = current_room
                    memory.ensure_room(current_room, new_exits)
                elif "It is pitch black" in out:
                    move_dir = DIR_ALIASES.get(cmd_lower)
                    if move_dir and move_dir in REVERSE_DIR and "Alas, you cannot go that way" not in out:
                        rev = REVERSE_DIR[move_dir]
                        pending_actions.append((rev, f"(retreat from pitch-black room via '{rev}')"))
                    current_room = None

                if cmd_lower.startswith("consider ") and "Consider killing who?" not in out:
                    first_line = out.splitlines()[0].strip()
                    if first_line:
                        memory.add_note(f"{current_room or 'Unknown'}: {command} -> {first_line}")

                if "You receive" in out and "experience" in out.lower():
                    kills += 1
                    xp_line = next((l.strip() for l in out.splitlines() if "You receive" in l), "")
                    if xp_line:
                        memory.add_note(f"{current_room or 'Combat'}: {xp_line}")
                    if "R.I.P." in out:
                        pending_actions.append(("get all corpse", "(loot defeated mob)"))
                        pending_actions.append(("wear all", "(equip any looted gear)"))

                if "kill him!" in out.lower() and "You are dead!" not in out and not pending_actions:
                    if final_stats.get("hp", 20) > 6:
                        pending_actions.append(("kill monster", "(engage mob per 'Kill him!' cue)"))

                if "You are dead!" in out:
                    deaths += 1
                    memory.add_note(f"Died in {current_room or 'combat'} — avoid or prepare better.")

                if "This zone is above your recommended level" in out and new_room:
                    memory.add_note(f"Warning: {new_room} is above recommended level; retreat back toward Temple.")

                move_dir = DIR_ALIASES.get(cmd_lower)
                if move_dir and ("seems to be closed" in out or "is closed" in out):
                    open_cmd = f"open door {move_dir}"
                    failed_here = memory.data["rooms"].get(current_room, {}).get("failed", []) if current_room else []
                    if open_cmd not in failed_here:
                        pending_actions.append((open_cmd, f"(auto-open closed door '{move_dir}')"))
                        pending_actions.append((move_dir, f"(retry '{move_dir}' after opening door)"))
                    else:
                        memory.record_failure(current_room, move_dir)
                elif cmd_lower.startswith("open ") and any(err in out for err in (
                    "locked", "There is no", "There doesn't seem to be", "can't", "You see no"
                )):
                    memory.record_failure(current_room, command)
                    dir_part = cmd_lower.split()[-1] if " " in cmd_lower else ""
                    if dir_part in DIR_ALIASES:
                        memory.record_failure(current_room, DIR_ALIASES[dir_part])
                        pending_actions.clear()
                elif any(err in out for err in (
                    "Alas, you cannot go that way",
                    "You do not see that here",
                    "You see nothing special.",
                    "Read what?",
                    "Consider killing who?",
                    "They aren't here",
                    "blocks your way",
                    "Huh!",
                )):
                    memory.record_failure(current_room, command)

            memory.save()
            last_output = out
            history.append((turn, command, truncate(out or "(no output)")))
            if args.delay > 0:
                time.sleep(args.delay)
            turn += 1

        print(f"[AGENT] Reached max turns ({args.turns}). Saving and quitting...", flush=True)
        client.send("score")
        end_score = client.read_turn(debounce=0.35, max_wait=1.5).strip()
        if end_score:
            final_stats.update(parse_score_stats(end_score))
            memory.data["latest_score"] = truncate(end_score)
        client.send("save")
        client.read_turn(debounce=0.3, max_wait=1.0)
        client.send("quit")
        client.read_turn(debounce=0.3, max_wait=1.0)
    finally:
        wall_seconds = round(time.monotonic() - run_start_ts, 2)
        xp_gain = final_stats.get("xp", 0) - start_stats.get("xp", 0)
        gold_gain = final_stats.get("gold", 0) - start_stats.get("gold", 0)
        level_gain = final_stats.get("level", 1) - start_stats.get("level", 1)
        summary = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "name": args.name,
            "model": args.model,
            "hybrid": not args.no_hybrid,
            "steps_run": steps_run,
            "commands_sent": commands_sent,
            "llm_calls": llm_calls,
            "start": start_stats,
            "final": final_stats,
            "xp_gain": xp_gain,
            "gold_gain": gold_gain,
            "level_gain": level_gain,
            "kills": kills,
            "deaths": deaths,
            "rooms_known": len(memory.data["rooms"]),
            "wall_seconds": wall_seconds,
            "xp_per_min": round((xp_gain / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0,
        }
        runs_dir.mkdir(parents=True, exist_ok=True)
        with (runs_dir / "summaries.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary) + "\n")
        print(f"[TELEMETRY] xp_gain={xp_gain} gold_gain={gold_gain} kills={kills} deaths={deaths} wall={wall_seconds}s", flush=True)
        memory.save()
        client.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
