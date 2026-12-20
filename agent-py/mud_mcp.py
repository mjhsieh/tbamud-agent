#!/usr/bin/env python3
"""Minimal stdlib-only MCP (stdio) server for playing tbaMUD.

Exposes:
- mud_connect: Connect and log into tbaMUD, initializing MemoryStore.
- mud_act: Send a MUD command, update map/memory, log to runs/live.log, and return output.
- mud_map: Inspect the current room, unexplored exits, BFS path hints, and learned notes.
- mud_disconnect: Save character, quit cleanly, and close the Telnet session.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.resolve()
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib import (  # noqa: E402
    DIR_ALIASES,
    REVERSE_DIR,
    MemoryStore,
    TelnetClient,
    is_in_combat,
    login_tbamud,
    parse_room,
    parse_score_stats,
    parse_zones,
    truncate,
)

SUPPORTED_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_MAX_LOG_BYTES = 256 * 1024
DEFAULT_LOG_BACKUPS = 5


def _get_code_version(repo_root: pathlib.Path = REPO_ROOT) -> str:
    """Return short git HEAD sha, plus a diff digest if agent-py has local edits."""
    try:
        head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        sha = head.stdout.strip() if head.returncode == 0 else ""
        if not sha:
            return "unknown"
        diff = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "HEAD", "--", "agent-py"],
            capture_output=True,
            timeout=2,
            check=False,
        )
        if diff.returncode == 0 and diff.stdout:
            digest = hashlib.sha256(diff.stdout).hexdigest()[:8]
            return f"{sha}-dirty-{digest}"
        return sha
    except (OSError, subprocess.SubprocessError):
        return "unknown"
FAILURE_MARKERS = (
    "Alas, you cannot go that way",
    "You do not see that here",
    "You see nothing special.",
    "They aren't here",
    "Consider killing who?",
    "You don't seem to have",
    "It seems to be locked",
    "The grate seems to be closed",
    "blocks your way",
    "Huh?!",
)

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
        "description": "Delegate N tactical turns to local apfel CLI (--schema --permissive) for a specific goal, pausing early if HP drops low or player dies. May take ~1-2 min at high turns when hint_only is false.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Short tactical goal (e.g. 'explore newbie zone and loot corpses')"},
                "turns": {"type": "integer", "description": "Max turns to run (1-15, default: 5)"},
                "stop_hp": {"type": "integer", "description": "Pause early if HP <= stop_hp (default: 8)"},
                "personality": {"type": "string", "description": "Player personality/priorities (default: thirst > hunger > coins)"},
                "hint_only": {"type": "boolean", "description": "Execute deterministic HINT directly when present, calling apfel only when HINT is None (default: false)"},
            },
            "required": ["goal"],
        },
    },
]

DEFAULT_PERSONALITY = "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse')."

APFEL_SCHEMA_PATH = HERE / "apfel_action_schema.json"
APFEL_SYSTEM_PROMPT = """You are an AI game assistant for a classic text-based medieval multiplayer dungeon game (tbaMUD). Pick ONE valid game command per turn based on fictional game state.
Rules:
1. If HINT is present, follow HINT directly.
2. Never repeat commands in AVOID, and ignore targets in SKIP_MOBS.
3. If Needs=none, never eat, drink, or recover.
Leave note empty "" unless you learn a concrete room/item fact.

Examples:
State: Room=Temple [n,e] | HINT: Explore exit -> use 'e' -> {"thought": "Follow HINT to explore east", "command": "e", "note": ""}
State: Room=Nexus | HINT: Loot corpse -> use 'get all corpse' -> {"thought": "Follow HINT to loot", "command": "get all corpse", "note": ""}
"""

_APFEL_SANITIZE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfragile little body\b", re.IGNORECASE), "fallen figure"),
    (re.compile(r"\bwill slowly die(?:, if not aided)?", re.IGNORECASE), "is nearly defeated"),
    (re.compile(r"\blies immobile on the ground, suffering\.\.\.", re.IGNORECASE), "is stunned"),
    (re.compile(r"\bsuffering\.\.\.", re.IGNORECASE), "stunned"),
    (re.compile(r"\bincapacitated\b", re.IGNORECASE), "stunned"),
    (re.compile(r"\bpierce\s+[^.!?\n]+?'s heart\b", re.IGNORECASE), "finish the target"),
    (re.compile(r"\bthe corpse of\b", re.IGNORECASE), "the remains of"),
    (re.compile(r"\bsnaps (?:his|her|its) teeth\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bclaws at you\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bstabs at you\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bdeath cry\b", re.IGNORECASE), "defeat cue"),
    (re.compile(r"\bmortally wounded\b", re.IGNORECASE), "critically low"),
    (re.compile(r"\blifeless heap\b", re.IGNORECASE), "defeated state"),
    (re.compile(r"\bheartbreaker\b", re.IGNORECASE), "finisher"),
    (re.compile(r"\bblood\b", re.IGNORECASE), "marks"),
    (re.compile(r"\br\.i\.p\.", re.IGNORECASE), "defeated"),
    (re.compile(r"\bdead!", re.IGNORECASE), "defeated!"),
)


def sanitize_for_apfel(text: str) -> str:
    """Replace graphic MUD flavor words with neutral game-state terms for apfel."""
    cleaned = text
    for pattern, repl in _APFEL_SANITIZE_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def find_apfel_bin() -> str:
    """Locate the apfel CLI executable."""
    found = shutil.which("apfel")
    if found:
        return found
    fallback = pathlib.Path.home() / "local" / "bin" / "apfel"
    if fallback.exists():
        return str(fallback)
    raise RuntimeError("apfel CLI not found in PATH or ~/local/bin/apfel")


def ask_apfel_cli(prompt: str, apfel_bin: str | None = None) -> tuple[str, str, str]:
    """Run one-shot apfel CLI with --schema and --permissive (no --serve needed)."""
    binary = apfel_bin or find_apfel_bin()
    proc = subprocess.run(
        [
            binary,
            "-s", APFEL_SYSTEM_PROMPT,
            "--schema", str(APFEL_SCHEMA_PATH),
            "--permissive",
            "--temperature", "0.2",
            "--max-tokens", "120",
            "-q",
            "-o", "json",
            prompt,
        ],
        text=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"apfel CLI failed ({proc.returncode}): {err}")

    outer = json.loads(proc.stdout.strip())
    inner = outer.get("content") if isinstance(outer, dict) and isinstance(outer.get("content"), str) else outer
    obj = json.loads(inner) if isinstance(inner, str) else inner
    cmd = str(obj.get("command", "")).strip().splitlines()[0].strip()
    thought = str(obj.get("thought", "")).strip()
    note = str(obj.get("note", "")).strip()
    return thought, cmd or "look", note


def ask_openai(
    api_url: str,
    model: str,
    user_prompt: str,
    api_key: str = "",
    max_tokens: int = 150,
    timeout: int = 60,
) -> tuple[str, str, str]:
    """Query an OpenAI-compatible /chat/completions endpoint with APFEL_SYSTEM_PROMPT."""
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    schema = json.loads(APFEL_SCHEMA_PATH.read_text(encoding="utf-8"))
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": APFEL_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "mud_action", "schema": schema, "strict": True},
        },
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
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


class MudSession:
    """Holds the active Telnet connection, MemoryStore, and live.log writer."""

    def __init__(
        self,
        runs_dir: pathlib.Path | None = None,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
        log_backups: int = DEFAULT_LOG_BACKUPS,
        code_version: str | None = None,
    ):
        self.runs_dir = runs_dir or (HERE / "runs")
        self.live_log = self.runs_dir / "live.log"
        self.max_log_bytes = max_log_bytes
        self.log_backups = max(0, log_backups)
        self.code_version = code_version if code_version is not None else _get_code_version()
        self.client: TelnetClient | None = None
        self.memory: MemoryStore | None = None
        self.current_room: str | None = None
        self.char_name: str = ""
        self.last_command: str = ""
        self.last_output: str = ""
        self._just_considered_safe: str | None = None
        self.hungry: bool = False
        self.thirsty: bool = False
        self.position: str = "standing"
        self.level: int = 1
        self.max_hp: int | None = None
        self.max_mv: int | None = None
        self.light_out: bool = False
        self.personality: str = DEFAULT_PERSONALITY
        self._recover_thirst_failed: bool = False
        self._recover_hunger_failed: bool = False
        self.food_status: str = "unknown"

    def _sync_light_from_text(self, text: str) -> None:
        lower = text.lower()
        if "it is pitch black" in lower or "flickers and goes out" in lower:
            self.light_out = True
        elif any(m in lower for m in ("you light ", "you hold a torch", "you hold a lantern", "used as light")):
            self.light_out = False

    def _sync_position_from_text(self, text: str) -> None:
        lower = text.lower()
        if "you go to sleep" in lower or "you are sleeping" in lower:
            self.position = "sleeping"
        elif "you sit down and rest" in lower or "you are resting" in lower:
            self.position = "resting"
        elif any(m in lower for m in ("you wake, and stand up", "you stand up", "you are standing", "already standing")):
            self.position = "standing"

    def _needs_rest(self, stats: dict | None = None) -> bool:
        s = stats if stats is not None else parse_score_stats(self.last_output)
        hp = s.get("hp")
        max_hp = s.get("max_hp") or self.max_hp
        mv = s.get("mv")
        low_hp = hp is not None and (hp <= int(max_hp * 0.55) if max_hp else hp <= 14)
        low_mv = mv is not None and mv <= 18
        return low_hp or low_mv

    def _sync_needs_from_text(self, text: str) -> None:
        lower = text.lower()
        if "you eat " in lower or "you are full." in lower or "you are no longer hungry." in lower:
            self.hungry = False
        if "you are hungry." in lower:
            self.hungry = True
        if "you don't feel thirsty any more." in lower or "you drink " in lower:
            self.thirsty = False
        if "you are thirsty." in lower:
            self.thirsty = True
        if "you don't seem to have a danish" in lower:
            self.food_status = "none"
        elif any(m in lower for m in ("you buy ", "you get a potato", "you get a danish", "you get some bread")):
            self.food_status = "yes"

    def _needs_label(self) -> str:
        needs = [n for n, active in (("hungry", self.hungry), ("thirsty", self.thirsty)) if active]
        return ",".join(needs) if needs else "none"

    def _live_log_version(self) -> str | None:
        if not self.live_log.exists():
            return None
        try:
            with self.live_log.open("r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().strip()
        except OSError:
            return None
        prefix = "# version: "
        return first_line[len(prefix) :] if first_line.startswith(prefix) else ""

    def _rotate_live_log(self) -> None:
        if not self.live_log.exists():
            return
        if self.log_backups <= 0:
            self.live_log.unlink()
            return
        for idx in range(self.log_backups - 1, 0, -1):
            src = self.runs_dir / f"{self.live_log.name}.{idx}"
            dst = self.runs_dir / f"{self.live_log.name}.{idx + 1}"
            if src.exists():
                src.replace(dst)
        self.live_log.replace(self.runs_dir / f"{self.live_log.name}.1")

    def _rotate_live_log_if_needed(self) -> None:
        if not self.live_log.exists() or self.live_log.stat().st_size == 0:
            return
        log_version = self._live_log_version()
        version_changed = bool(self.code_version) and log_version != self.code_version
        size_exceeded = self.max_log_bytes > 0 and self.live_log.stat().st_size >= self.max_log_bytes
        if version_changed or size_exceeded:
            self._rotate_live_log()

    def log_live(self, text: str) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._rotate_live_log_if_needed()
        needs_header = not self.live_log.exists() or self.live_log.stat().st_size == 0
        ts = time.strftime("%H:%M:%S")
        with self.live_log.open("a", encoding="utf-8") as fh:
            if needs_header and self.code_version:
                fh.write(f"# version: {self.code_version}\n")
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
                if rev and rev in exits:
                    self.memory.record_move(new_room, rev, self.current_room)
            self.current_room = new_room

    def connect(
        self,
        name: str = "Agy",
        password: str = "pass1234",
        char_class: str = "w",
        host: str = "127.0.0.1",
        port: int = 4000,
        memory_ttl: float = 0.0,
        memory_path: pathlib.Path | None = None,
        enforce_repo_root: bool = True,
    ) -> str:
        if enforce_repo_root:
            cwd = pathlib.Path.cwd().resolve()
            if cwd != REPO_ROOT and REPO_ROOT not in cwd.parents:
                raise RuntimeError(f"tbamud MCP is restricted to {REPO_ROOT} (current cwd: {cwd}).")
        if self.client is not None:
            self.disconnect()

        mem_path = memory_path or (HERE / f"memory_{name.lower()}.json")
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
            self.last_output = opening
            self._sync_needs_from_text(opening)
            self._sync_position_from_text(opening)
            self._sync_light_from_text(opening)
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

        cmd_lower = cmd.lower()
        if cmd_lower.startswith("goto "):
            return self.goto(cmd[5:].strip())
        if cmd_lower == "recover":
            return self.recover()
        try:
            if cmd_lower == "wait":
                wait_sec = max(debounce, 2.0)
                self.log_live(f"[WAIT {wait_sec:.1f}s]")
                out = self.client.read_turn(debounce=wait_sec, max_wait=max(wait_sec + 1.5, 4.5)).strip()
            else:
                self.last_command = cmd
                self.log_live(f"[CMD ->] {cmd}")
                self.client.send(cmd)
                out = self.client.read_turn(debounce=debounce, max_wait=4.5).strip()
        except (ConnectionError, OSError) as exc:
            self.log_live(f"=== CONNECTION LOST ({exc}) ===")
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None
            raise RuntimeError(f"Connection lost ({exc}). Call mud_connect to reconnect.") from exc
        self.log_live(f"[SERVER]\n{out}")
        self.last_output = out
        self._sync_needs_from_text(out)
        self._sync_position_from_text(out)
        self._sync_light_from_text(out)

        move_dir = DIR_ALIASES.get(cmd_lower)
        self._sync_room_from_text(out, move_dir=move_dir)

        if any(err in out for err in FAILURE_MARKERS):
            self.memory.record_failure(self.current_room, cmd)

        if "You have " in out and ("exp," in out or "hit," in out):
            parsed = parse_score_stats(out)
            if parsed:
                self.memory.data["latest_score"] = truncate(out)
                if "level" in parsed:
                    self.level = parsed["level"]
                if "max_hp" in parsed:
                    self.max_hp = parsed["max_hp"]
                if "max_mv" in parsed:
                    self.max_mv = parsed["max_mv"]

        if cmd_lower.startswith("consider ") and " " in cmd_lower:
            target = cmd_lower.split(None, 1)[1].strip()
            safe = self.memory.record_consider(target, out, level=self.level)
            if safe and not any(target in s or s in target for s in self.memory.zero_xp_mobs()):
                self._just_considered_safe = target
            else:
                self._just_considered_safe = None
        else:
            self._just_considered_safe = None
        if (zones := parse_zones(out)):
            self.memory.update_zones(zones)

        xp_m = re.search(
            r"^(?:The\s+)?(.+?)\s+is dead!\s+R\.I\.P\.\s+You receive (\d+|one lousy|no) experience points?\.",
            out,
            re.MULTILINE,
        )
        if xp_m:
            raw_xp = xp_m.group(2)
            xp_val = 1 if raw_xp == "one lousy" else (0 if raw_xp == "no" else int(raw_xp))
            mob_name = xp_m.group(1)
            self.memory.record_mob_xp(mob_name, xp_val, room=self.current_room)
            if xp_val > 1 and self.memory.is_mob_safe(mob_name, level=self.level) is None:
                self.memory.record_consider(mob_name, "The perfect match!", level=self.level)

        gold_m = re.search(r"from the corpse of (?:the\s+)?(.+?)\.\s+There were (\d+) coins\.", out)
        if gold_m:
            self.memory.record_loot_gold(gold_m.group(1), int(gold_m.group(2)))

        if note.strip():
            self.memory.add_note(note)

        self.memory.save()
        return self._format_turn_result(out)

    def map_summary(self) -> str:
        if self.memory is None:
            return "Not connected yet (no active MemoryStore). Call mud_connect first."
        return self.memory.format_pinned_context(self.current_room, level=self.level)

    def _goto_target(self, target: str) -> tuple[bool, str]:
        """Navigate along shortest mapped BFS path in MemoryStore; return (arrived, formatted_text)."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        found = self.memory.find_path(self.current_room or "", target)
        if found is None:
            temple_rooms = [r for r in self.memory.data["rooms"] if "the temple of midgaard" in r.lower()]
            can_reach_from_temple = any(self.memory.find_path(tr, target) is not None for tr in temple_rooms)
            if not can_reach_from_temple:
                return False, self._format_turn_result(f"No mapped path found to {target!r}.")
            self.act("recall")
            found = self.memory.find_path(self.current_room or "", target)
            if found is None:
                return False, self._format_turn_result(f"No mapped path found to {target!r}.")
        matched_room, dirs = found
        if not dirs:
            return True, self._format_turn_result(f"Already at {matched_room}.")

        self.log_live(f"=== GOTO {target!r} -> {matched_room} ({','.join(dirs)}) ===")
        for step_dir in dirs:
            self.act(step_dir)
            self.auto_open_door_if_closed(step_dir)
            if "The door seems to be closed." in self.last_output:
                return False, self._format_turn_result(f"Stopped goto {target!r} at closed door {step_dir!r}.\n\n{self.last_output}")
            if is_in_combat(self.last_output):
                return False, self._format_turn_result(f"Stopped goto {target!r} due to combat!\n\n{self.last_output}")
            if any(err in self.last_output for err in FAILURE_MARKERS):
                room_entry = self.memory.data["rooms"].get(self.current_room or "", {})
                room_entry.get("neighbors", {}).pop(step_dir, None)
                self.memory.save()
                return False, self._format_turn_result(f"Stopped goto {target!r} at blocked step {step_dir!r}.\n\n{self.last_output}")
        arrived = target.lower() in (self.current_room or "").lower()
        return arrived, self._format_turn_result(f"Arrived at {self.current_room} via {','.join(dirs)}.\n\n{self.last_output}")

    def goto(self, target: str) -> str:
        """Navigate along shortest mapped BFS path in MemoryStore to a room matching target."""
        _, text = self._goto_target(target)
        return text

    def recover(self) -> str:
        """Solve thirst > hunger, then rest/sleep if HP or stamina is low."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        actions_taken: list[str] = []
        if self.thirsty:
            arrived, _ = self._goto_target("Temple Square")
            if arrived:
                self.act("drink fountain")
                actions_taken.append("drink fountain")
            self._recover_thirst_failed = self.thirsty
        else:
            self._recover_thirst_failed = False

        if self.hungry:
            need_bakery = self.food_status == "none"
            if not need_bakery:
                self.act("eat danish")
                lower_out = self.last_output.lower()
                need_bakery = "you don't seem to have" in lower_out or "you do not see" in lower_out
                if not need_bakery:
                    actions_taken.append("eat danish")
            if need_bakery:
                arrived, _ = self._goto_target("Bakery")
                if arrived:
                    self.act("buy 2 danish")
                    self.act("eat danish")
                    actions_taken.append("bakery -> buy 2 danish -> eat danish")
            self._recover_hunger_failed = self.hungry
        else:
            self._recover_hunger_failed = False

        if self.light_out:
            self.act("hold torch")
            lower_out = self.last_output.lower()
            if "don't" in lower_out or "do not" in lower_out:
                arrived, _ = self._goto_target("General Store")
                if arrived:
                    self.act("buy torch")
                    self.act("hold torch")
                    actions_taken.append("general store -> buy torch -> hold torch")
            else:
                actions_taken.append("hold torch")
        if not is_in_combat(self.last_output) and self._needs_rest():
            self.act("sleep")
            self.act("wait", debounce=2.5)
            self.act("stand")
            actions_taken.append("sleep -> wait -> stand")
        if not actions_taken:
            if self.thirsty or self.hungry:
                return self._format_turn_result("Recovery skipped: target location unmapped or unreachable.")
            return self._format_turn_result("Neither thirsty, hungry, nor low on HP/stamina.")
        return self._format_turn_result(f"Recovered ({', '.join(actions_taken)}).\n\n{self.last_output}")

    def _has_mapped_room(self, fragment: str) -> bool:
        if self.memory is None:
            return False
        frag = fragment.lower()
        return any(frag in room.lower() for room in self.memory.data.get("rooms", {}))

    def _recovery_blocked(self) -> bool:
        if self.thirsty and self._recover_thirst_failed and not self._has_mapped_room("temple square"):
            return True
        if self.hungry and self._recover_hunger_failed and self.food_status == "none" and not self._has_mapped_room("bakery"):
            return True
        return False

    def _recovery_hint(self) -> str | None:
        room = self.current_room or ""
        if self.thirsty:
            if "Temple Square" in room:
                return "Solve thirst -> use 'drink fountain'"
            return None if self._recovery_blocked() else "Solve thirst -> use 'recover'"
        if self.hungry:
            if "The Bakery" in room:
                return "Solve hunger -> use 'buy 2 danish'"
            return None if self._recovery_blocked() else "Solve hunger -> use 'recover'"
        return None

    def _unknown_npc_keyword(self) -> str | None:
        """Extract a target keyword for the first un-considered NPC line in last_output."""
        m = re.search(r"\[\s*Exits:[^\]]*\]", self.last_output)
        if not m:
            return None
        skip_words = (
            "corpse", "fountain", "board", "teleporter", "teller machine",
            "sign", "note", "chest", "lying here", "dropped here",
            "left here", "growing here", "babbles here",
        )
        mob_verbs = r"\s+(?:is here|stands here|sits here|is scuttling|is sneaking|is wandering|is roaming|is sniffing|is looking|is waiting)\b"
        considered = self.memory.data.get("mob_consider", {}) if self.memory else {}
        for line in self.last_output[m.end():].splitlines():
            s = line.strip()
            low = s.lower()
            if not s or re.match(r"^\d+H\s+\d+M\s+\d+V\b", s) or any(w in low for w in skip_words):
                continue
            if not re.search(mob_verbs, low):
                continue
            subj = re.split(r"\s+(?:is|stands|sits|lies|watches|looks)\b", low, maxsplit=1)[0]
            words = re.findall(r"[a-z]{3,}", subj)
            if not words:
                continue
            kw = words[-1]
            if f"consider {kw}" in self.memory.data.get("rooms", {}).get(self.current_room or "", {}).get("failed", []):
                continue
            if kw not in considered:
                return kw
        return None

    def _prioritized_hint(
        self,
        unexplored: list[str],
        path_hint: tuple[str, str] | None,
        stats: dict,
        failed: list[str],
    ) -> str | None:
        """Return a single highest-priority HINT line for apfel."""
        lower = self.last_output.lower()
        in_combat = is_in_combat(self.last_output)
        hp = stats.get("hp")
        if in_combat and hp is not None and hp <= 8:
            return "HP critical! Use 'flee'"
        if in_combat:
            return "In combat -> use 'kick' or 'wait'"
        if self.position != "standing" and not self._needs_rest(stats):
            return "Recovered -> use 'stand'"
        if self.light_out:
            return "Pitch black -> use 'hold torch'"
        if 'labeled "teleporter"' in lower:
            return "Useful item -> use 'get teleporter'"
        if "r.i.p." in lower:
            return "Loot corpse -> use 'get all corpse'"
        if (rec := self._recovery_hint()) is not None:
            if "eat danish" in failed and self.hungry and not self.thirsty:
                return "No food in bag -> use 'recover'"
            return rec
        if self._needs_rest(stats):
            return "Low HP/stamina -> use 'recover'"
        last_dir = DIR_ALIASES.get(self.last_command.lower())
        if "the door seems to be closed." in lower and last_dir:
            return f"Door closed -> use 'open door {last_dir}'"
        if getattr(self, "_just_considered_safe", None):
            return f"Safe XP target -> use 'kill {self._just_considered_safe}'"
        skip = set(self.memory.zero_xp_mobs()) if self.memory else set()
        live_lower = "\n".join(l for l in lower.splitlines() if "corpse of" not in l)
        if self.memory:
            for mob_key in sorted(self.memory.data.get("mob_consider", {})):
                if mob_key in live_lower and not any(mob_key in s or s in mob_key for s in skip):
                    safety = self.memory.is_mob_safe(mob_key, level=self.level)
                    if safety is True:
                        return f"Safe XP target -> use 'kill {mob_key}'"
                    if safety is None:
                        return f"Re-check target -> use 'consider {mob_key}'"
        if "kill him!" in lower and not any("newbie monster" in s for s in skip):
            return "Hostile cue -> use 'kill monster'"
        if (npc_kw := self._unknown_npc_keyword()) is not None:
            if not any(npc_kw in s or s in npc_kw for s in skip):
                return f"Unknown NPC -> use 'consider {npc_kw}'"
        if "sign" in lower and "read" in lower:
            return "Unread sign -> use 'read sign'"
        if unexplored:
            return f"Explore exit -> use '{unexplored[0]}'"
        if path_hint:
            return f"Follow path -> use '{path_hint[0]}'"
        return None

    def _build_apfel_prompt(
        self,
        goal: str,
        recent: list[str],
        personality: str = "",
        sanitize: bool = True,
    ) -> str:
        assert self.memory is not None
        room_info = self.memory.data["rooms"].get(self.current_room or "", {})
        exits = room_info.get("exits", [])
        neighbors = room_info.get("neighbors", {})
        unexplored = self.memory.unexplored_exits(self.current_room)
        failed = room_info.get("failed", [])
        hint = self.memory.next_step_to_unexplored(self.current_room or "")
        stats = parse_score_stats(self.last_output)
        hp_str = f"{stats['hp']}H" if "hp" in stats else "unknown"
        in_combat = "yes" if is_in_combat(self.last_output) else "no"
        eff_personality = personality or self.personality
        if eff_personality == DEFAULT_PERSONALITY and not self.thirsty and not self.hungry:
            eff_personality = "Needs=none (do NOT drink/eat/recover unless Needs shows thirsty/hungry). Focus on GOAL."
        lines = [
            f"PERSONALITY: {eff_personality}",
            f"GOAL: {goal}",
            f"STATE: Room={self.current_room or 'Unknown'} | HP={hp_str} | IN_COMBAT={in_combat} | Needs={self._needs_label()} | Food={self.food_status} | Unexplored={','.join(unexplored) or 'none'}",
        ]
        if exits:
            exits_desc = ", ".join(f"{d}->{neighbors[d]}" if d in neighbors else f"{d}->?" for d in exits)
            lines.append(f"EXITS: {exits_desc}")
        if (self.thirsty or self.hungry) and self._recovery_blocked():
            lines.append("NEEDS_NOTE: Food/water not in bag and Bakery/fountain not mapped yet; explore to find them.")
        if (single_hint := self._prioritized_hint(unexplored, hint, stats, failed)) is not None:
            lines.append(f"HINT: {single_hint}")
        if (skip := self.memory.zero_xp_mobs()):
            lines.append(f"SKIP_MOBS (0 XP): {', '.join(skip)}")
        if failed:
            lines.append(f"AVOID: {', '.join(failed)}")
        clean = sanitize_for_apfel if sanitize else (lambda s: s)
        if recent:
            lines.append("RECENT: " + " ; ".join(clean(r) for r in recent[-2:]))
        lines.append(f"SERVER:\n{clean(truncate(self.last_output, 450))}")
        return "\n".join(lines)

    def auto_open_door_if_closed(self, cmd: str) -> None:
        """If a movement command hit a closed door, open it and retry once."""
        assert self.memory is not None
        move_dir = DIR_ALIASES.get(cmd.strip().lower())
        if not move_dir or "The door seems to be closed." not in self.last_output:
            return
        open_cmd = f"open door {move_dir}"
        failed_here = self.memory.data["rooms"].get(self.current_room or "", {}).get("failed", [])
        if open_cmd in failed_here:
            return
        self.act(open_cmd)
        if "Okay." in self.last_output:
            self.act(move_dir)
        else:
            self.memory.record_failure(self.current_room, open_cmd)
            self.memory.record_failure(self.current_room, move_dir)

    @staticmethod
    def _extract_hint_command(hint: str | None) -> str | None:
        if not hint:
            return None
        m = re.search(r"use '([^']+)'", hint, re.IGNORECASE)
        return m.group(1) if m else None

    def _current_hint(self) -> str | None:
        assert self.memory is not None
        room_info = self.memory.data["rooms"].get(self.current_room or "", {})
        unexplored = self.memory.unexplored_exits(self.current_room)
        failed = room_info.get("failed", [])
        path_hint = self.memory.next_step_to_unexplored(self.current_room or "")
        stats = parse_score_stats(self.last_output)
        return self._prioritized_hint(unexplored, path_hint, stats, failed)

    def autopilot(
        self,
        goal: str,
        turns: int = 5,
        stop_hp: int = 8,
        personality: str = "",
        hint_only: bool = False,
    ) -> str:
        """Delegate N tactical turns to local apfel CLI, pausing early on low HP or death."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        if personality.strip():
            self.personality = personality.strip()
        max_turns = max(1, min(15, turns))
        apfel_bin: str | None = None
        self.log_live(f"=== AUTOPILOT START (turns={max_turns}, stop_hp={stop_hp}, hint_only={hint_only}) goal={goal!r} ===")
        trace: list[str] = []
        recent: list[str] = []
        stop_reason = f"completed {max_turns} turns"
        hint_total = 0
        hint_followed = 0

        for step in range(1, max_turns + 1):
            hint_line = self._current_hint()
            hint_cmd = self._extract_hint_command(hint_line)
            if hint_only and hint_cmd is not None:
                cmd = hint_cmd
                thought = f"hint-only: {hint_line}"
                note = ""
            else:
                if apfel_bin is None:
                    apfel_bin = find_apfel_bin()
                prompt = self._build_apfel_prompt(goal, recent, personality=self.personality)
                try:
                    thought, cmd, note = ask_apfel_cli(prompt, apfel_bin=apfel_bin)
                except RuntimeError as exc:
                    self.log_live(f"[APFEL #{step}] hint={hint_line!r} | error={exc}")
                    stop_reason = f"apfel error: {exc}"
                    break
            if hint_cmd is not None:
                hint_total += 1
                cmd_norm = cmd.strip().lower()
                if cmd_norm == hint_cmd.lower() or ("'kick' or 'wait'" in (hint_line or "") and cmd_norm in ("kick", "wait")):
                    hint_followed += 1
            self.log_live(f"[APFEL #{step}] hint={hint_line!r} | cmd={cmd!r} | thought={thought}")
            self.act(cmd, note=note)
            self.auto_open_door_if_closed(cmd)
            trace.append(f"{step}. {cmd} -> {self.current_room or '?'} ({thought})")
            recent.append(f"{cmd} -> {truncate(self.last_output, 100)}")

            if "You are dead!" in self.last_output:
                stop_reason = "player died"
                break
            hp = parse_score_stats(self.last_output).get("hp")
            if hp is not None and hp <= stop_hp:
                stop_reason = f"low HP ({hp} <= {stop_hp})"
                break

        adherence = (
            f"HINT adherence: {hint_followed}/{hint_total} ({round(100 * hint_followed / hint_total)}%)"
            if hint_total
            else "HINT adherence: n/a (0 hints)"
        )
        self.log_live(f"=== AUTOPILOT END ({stop_reason} | {adherence}) ===")
        return (
            f"[AUTOPILOT] Stopped: {stop_reason} | {adherence}\n"
            f"Room: {self.current_room or 'Unknown'} | Known rooms: {len(self.memory.data['rooms'])}\n"
            + "\n".join(trace)
            + f"\n\nLast server output:\n{self.last_output}"
        )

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
        unexplored = self.memory.unexplored_exits(self.current_room)
        header = (
            f"[STATE] Room: {self.current_room or 'Unknown'} | "
            f"Exits: {','.join(exits) or '-'} | "
            f"Unexplored: {','.join(unexplored) or 'none'} | "
            f"Needs: {self._needs_label()} | "
            f"Known rooms: {len(self.memory.data['rooms'])}"
        )
        return f"{header}\n\n{server_text}"


def handle_tool_call(session: MudSession, name: str, args: dict[str, Any]) -> tuple[str, bool]:
    """Dispatch an MCP tools/call request and return (text, is_error)."""
    try:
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
