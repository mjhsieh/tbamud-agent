"""Stateful MUD session engine (Telnet, MemoryStore, policy hints, recovery, autopilot)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import pathlib
import re
import subprocess
import time
from typing import Any

from mud_lib import advisor as _advisor_mod
from mud_lib import llm as _llm_mod
from mud_lib import policy as _policy_mod
from mud_lib import skills as _skills_mod
from mud_lib.memory import MemoryStore
from mud_lib.parser import (
    DIR_ALIASES,
    REVERSE_DIR,
    is_in_combat,
    parse_inventory_items,
    parse_room,
    parse_room_details,
    parse_room_items,
    parse_score_stats,
    parse_zones,
    truncate,
)
from mud_lib.skills import _EDIBLE_KEYWORDS, _find_edible_keyword  # noqa: F401
from mud_lib.telnet import TelnetClient, login_tbamud

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = AGENT_DIR.parent.resolve()

DEFAULT_MAX_LOG_BYTES = 256 * 1024
DEFAULT_LOG_BACKUPS = 5
DEFAULT_MAX_JSONL_BYTES = 1024 * 1024
DEFAULT_JSONL_BACKUPS = 3


def rotate_file_if_needed(path: pathlib.Path, max_bytes: int, backups: int = 3) -> None:
    """Rotate `path` to `.1`..`.backups` when its size reaches `max_bytes`."""
    if max_bytes <= 0 or not path.exists() or path.stat().st_size < max_bytes:
        return
    if backups <= 0:
        path.unlink()
        return
    for idx in range(backups - 1, 0, -1):
        src = path.parent / f"{path.name}.{idx}"
        dst = path.parent / f"{path.name}.{idx + 1}"
        if src.exists():
            src.replace(dst)
    path.replace(path.parent / f"{path.name}.1")

_MODULE_MTIMES: dict[str, float] = {}


def _reload_if_changed() -> list[str]:
    """Hot-reload mud_lib.llm / mud_lib.skills / mud_lib.policy when their source files change on disk."""
    reloaded: list[str] = []
    dep_reloaded = False
    for mod in (_llm_mod, _advisor_mod, _skills_mod, _policy_mod):
        path = getattr(mod, "__file__", None)
        if not path:
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        prev = _MODULE_MTIMES.get(path)
        if prev is None:
            _MODULE_MTIMES[path] = mtime
        elif mtime != prev or (mod is _policy_mod and dep_reloaded):
            importlib.reload(mod)
            _MODULE_MTIMES[path] = mtime
            reloaded.append(mod.__name__)
            if mod in (_llm_mod, _skills_mod):
                dep_reloaded = True
    if _skills_mod.SKILLS_DIR.is_dir():
        skills_changed = False
        for json_path in sorted(_skills_mod.SKILLS_DIR.glob("*.json")):
            key = str(json_path)
            try:
                mtime = os.path.getmtime(json_path)
            except OSError:
                continue
            prev = _MODULE_MTIMES.get(key)
            if prev is None:
                _MODULE_MTIMES[key] = mtime
            elif mtime != prev:
                _MODULE_MTIMES[key] = mtime
                skills_changed = True
        if skills_changed:
            _skills_mod.DEFAULT_SKILLS = _skills_mod.load_skills_from_dir()
            importlib.reload(_policy_mod)
            reloaded.append("skills/*.json")
    return reloaded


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
    "It is locked",
    "The grate seems to be closed",
    "You need a boat to go there",
    "Entrance is Prohibited",
    "blocks your way",
    "Huh?!",
)


class MudSession:
    """Holds the active Telnet connection, MemoryStore, and live.log writer."""

    def __init__(
        self,
        runs_dir: pathlib.Path | None = None,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
        log_backups: int = DEFAULT_LOG_BACKUPS,
        code_version: str | None = None,
        max_jsonl_bytes: int = DEFAULT_MAX_JSONL_BYTES,
        jsonl_backups: int = DEFAULT_JSONL_BACKUPS,
    ):
        self.runs_dir = runs_dir or (AGENT_DIR / "runs")
        self.live_log = self.runs_dir / "live.log"
        self.gameplay_log = self.runs_dir / "gameplay.jsonl"
        self.override_queue = self.runs_dir / "override.queue"
        self.max_log_bytes = max_log_bytes
        self.log_backups = max(0, log_backups)
        self.max_jsonl_bytes = max_jsonl_bytes
        self.jsonl_backups = max(0, jsonl_backups)
        self.code_version = code_version if code_version is not None else _get_code_version()
        self.client: TelnetClient | None = None
        self.memory: MemoryStore | None = None
        self.current_room: str | None = None
        self.char_name: str = ""
        self.last_command: str = ""
        self.last_move_dir: str = ""
        self.last_output: str = ""
        self.last_raw_output: str = ""
        self.last_room_output: str = ""
        self._just_considered_safe: str | None = None
        self._looked_npcs: set[str] = set()
        self.hungry: bool = False
        self.thirsty: bool = False
        self.position: str = "standing"
        self.level: int = 1
        self.max_hp: int | None = None
        self.max_mv: int | None = None
        self._prev_hp: int | None = None
        self.last_death: dict[str, Any] | None = None
        self._death_this_act: bool = False
        self.light_out: bool = False
        self.need_light_swap: bool = False
        self.need_light_buy: bool = False
        self._dark_backouts: int = 0
        self.room_items: list[str] = []
        self.unlooted_corpses: int = 0
        self.empty_corpses: int = 0
        self.corpse_loot_done: bool = False
        self.corpse_sac_done: bool = False
        self.ghost_exits: int = 0
        self._dark_entry: tuple[str, str] | None = None
        self.personality: str = ""
        self._recover_thirst_failed: bool = False
        self._recover_thirst_cooldown: int = 0
        self._recover_hunger_failed: bool = False
        self._recover_hunger_cooldown: int = 0
        self._in_macro: bool = False
        self.food_status: str = "unknown"
        self.water_status: str = "unknown"
        self.bag_full: bool = False
        self.bag_items: list[str] = []
        self.has_teleporter: bool = False
        self.practice_pending: bool = False
        self.has_kick: bool = True
        self.gold: int = 0
        self.bank_gold: int = 0
        self._bank_checked_empty: bool = False
        self.has_long_sword: bool = False
        self._upgrade_withdraw_active: bool = False

    def _sync_contains_from_text(self, text: str, cmd_lower: str, room_changed: bool) -> None:
        """Maintain structured `contains` state for current-room ground items and corpses."""
        low = text.lower()
        if room_changed:
            self.room_items = parse_room_items(text)
            self.unlooted_corpses = 0
            self.empty_corpses = 0
            self.corpse_loot_done = False
            self.corpse_sac_done = False
        elif parse_room(text)[0]:
            self.room_items = parse_room_items(text)

        if "is dead! r.i.p." in low:
            self.unlooted_corpses += 1
            self.corpse_loot_done = False
            self.corpse_sac_done = False
        if cmd_lower == "get all corpse":
            self.unlooted_corpses = 0
            self.corpse_loot_done = True
            if "seems to be empty" in low:
                self.empty_corpses = max(self.empty_corpses, 1)
                self.corpse_sac_done = False
        elif cmd_lower == "sac corpse":
            self.empty_corpses = 0
            self.unlooted_corpses = 0
            self.corpse_sac_done = True
        elif "the corpse of" in low and "seems to be empty" in low:
            self.empty_corpses = max(self.empty_corpses, 1)
            self.unlooted_corpses = 0
            self.corpse_sac_done = False

        for gm in re.finditer(r"you get ([^.\n]+)\.", text, re.IGNORECASE):
            got = gm.group(1).strip().lower()
            if " from " not in got:
                got_core = re.sub(r"^(?:a|an|the|some)\s+", "", got).strip()
                if got_core:
                    self.room_items = [item for item in self.room_items if got_core not in item.lower()]
        for dm in re.finditer(r"you drop ([^.\n]+)\.", text, re.IGNORECASE):
            dropped = dm.group(1).strip()
            if dropped and all(dropped.lower() not in item.lower() for item in self.room_items):
                self.room_items.append(f"{dropped} has been dropped here.")

    def _sync_light_from_text(self, text: str) -> None:
        lower = text.lower()
        if "flickers and goes out" in lower:
            self.light_out = True
            self.need_light_swap = True
        elif "it is pitch black" in lower:
            self.light_out = True
            self._dark_backouts += 1
        elif any(
            m in lower
            for m in ("you light ", "you hold a torch", "you hold a lantern", "used as light", "already using a light")
        ):
            self.light_out = False
            self.need_light_swap = False
            self.need_light_buy = False
            self._dark_backouts = 0
        elif "don't seem to have a torch" in lower or "do not have a torch" in lower:
            self.need_light_swap = False
            self.need_light_buy = True
        elif re.search(r"\[\s*exits:[^\]]*\]", lower):
            self.light_out = False
            self._dark_backouts = 0

    def _sync_position_from_text(self, text: str) -> None:
        lower = text.lower()
        if any(m in lower for m in ("you wake, and stand up", "you stand up", "you are standing", "already standing")):
            self.position = "standing"
        elif any(m in lower for m in ("you awaken, and sit up", "you are already awake", "you sit down and rest", "you are resting", "you are sitting")):
            self.position = "resting"
        elif any(m in lower for m in ("you go to sleep", "you are sleeping", "already sleeping", "in your dreams, or what?")):
            self.position = "sleeping"

    def _needs_rest(self, stats: dict | None = None) -> bool:
        s = stats if stats is not None else parse_score_stats(self.last_output)
        hp = s.get("hp")
        max_hp = s.get("max_hp") or self.max_hp
        mv = s.get("mv")
        low_hp = hp is not None and (hp <= int(max_hp * 0.55) if max_hp else hp <= 14)
        low_mv = mv is not None and mv <= 4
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
        if (
            any(m in lower for m in ("you don't seem to have", "you do not seem to have", "you don't have", "you do not have"))
            and _find_edible_keyword(lower) is not None
        ):
            self.food_status = "none"
        elif ("you buy " in lower or "you get " in lower) and _find_edible_keyword(lower) is not None:
            self.food_status = "yes"
        if "it is empty." in lower or "you don't seem to have a canteen" in lower:
            self.water_status = "none"
        elif "you gently fill a canteen" in lower or "you fill a canteen" in lower:
            self.water_status = "yes"
        if "you are carrying:" in lower:
            self.food_status = "yes" if _find_edible_keyword(lower) is not None else "none"
            if any(w in lower for w in ("canteen", "waterskin")):
                if self.water_status == "unknown":
                    self.water_status = "yes"
            else:
                self.water_status = "none"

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

    def log_gameplay_step(self, record: dict[str, Any]) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        rotate_file_if_needed(self.gameplay_log, self.max_jsonl_bytes, self.jsonl_backups)
        with self.gameplay_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _pop_override_command(self) -> str | None:
        if not self.override_queue.exists():
            return None
        try:
            lines = [ln.strip() for ln in self.override_queue.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                self.override_queue.unlink(missing_ok=True)
                return None
            cmd, rest = lines[0], lines[1:]
            if rest:
                tmp = self.override_queue.with_name(self.override_queue.name + ".tmp")
                tmp.write_text("\n".join(rest) + "\n", encoding="utf-8")
                os.replace(tmp, self.override_queue)
            else:
                self.override_queue.unlink(missing_ok=True)
            return cmd
        except OSError:
            return None

    def _sync_room_from_text(self, text: str, move_dir: str | None = None) -> None:
        assert self.memory is not None
        raw_room, exits, fingerprint = parse_room_details(text)
        if raw_room:
            if hasattr(self.memory, "resolve_room_key"):
                new_room = self.memory.resolve_room_key(raw_room, fingerprint, exits)
            else:
                new_room = raw_room
                self.memory.ensure_room(new_room, exits)
            if (
                move_dir
                and self.current_room
                and not any(err in text for err in FAILURE_MARKERS)
                and (new_room != self.current_room or move_dir in exits)
            ):
                self.memory.record_move(self.current_room, move_dir, new_room)
                if new_room != self.current_room:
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

        self.last_death = None
        self._death_this_act = False
        self.has_teleporter = False
        mem_path = memory_path or (AGENT_DIR / f"memory_{name.lower()}.json")
        self.memory = MemoryStore(mem_path, ttl_hours=memory_ttl)
        self.bank_gold = int(self.memory.data.get("bank_gold", 0))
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
            self.last_raw_output = getattr(self.client, "last_raw", opening)
            self.last_room_output = opening if parse_room(opening)[0] else ""
            self._sync_needs_from_text(opening)
            self._sync_position_from_text(opening)
            self._sync_light_from_text(opening)
            self._sync_room_from_text(opening)
            self._kickoff_state()
            self.memory.save()
            return self._format_turn_result(opening)
        except Exception:
            self.close_quietly()
            raise

    def _kickoff_state(self) -> None:
        """Populate level, max_hp/max_mv, position, food, and water on connect without losing room text."""
        opening = self.last_output
        for cmd in ("score", "inventory"):
            self.act(cmd, debounce=0.35)
        self.last_output = opening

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
        pre_hp = parse_score_stats(self.last_output).get("hp")
        if pre_hp is not None:
            self._prev_hp = pre_hp
        pre_death_room = self.current_room
        self._death_this_act = False
        try:
            if cmd_lower == "wait":
                self.last_command = cmd
                default_wait = 30.0 if self.position != "standing" else 2.0
                wait_sec = max(debounce, default_wait)
                self.log_live(f"[WAIT {wait_sec:.1f}s]")
                out = self.client.read_turn(debounce=wait_sec, max_wait=max(wait_sec + 2.0, 4.5)).strip()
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
        self.last_raw_output = getattr(self.client, "last_raw", out)
        if parse_room(out)[0]:
            self.last_room_output = out
        if not self._in_macro:
            if self._recover_thirst_cooldown > 0:
                self._recover_thirst_cooldown -= 1
            if self._recover_hunger_cooldown > 0:
                self._recover_hunger_cooldown -= 1
        self._sync_needs_from_text(out)
        self._sync_position_from_text(out)
        self._sync_light_from_text(out)
        prev_room = self.current_room
        low_out = out.lower()
        if "you can't carry that many items" in low_out:
            self.bag_full = True
            self.bag_items = []
        elif cmd_lower.startswith(("sell ", "junk ", "drop ", "eat ")):
            if any(m in low_out for m in ("don't seem to have", "do not seem to have", "you don't have", "you do not have")):
                self.bag_items = []
            elif "does not seem interested" not in low_out:
                self.bag_full = False
                self.bag_items = []
        if "you rise a level!" in low_out:
            self.practice_pending = True
        elif cmd_lower == "practice" or "you have 0 practice sessions" in low_out:
            self.practice_pending = False
        if cmd_lower == "kick" and "you have no idea how" in low_out:
            self.has_kick = False
        elif cmd_lower.startswith("practice") and ("you practice for a while" in low_out or "already learned" in low_out):
            self.has_kick = True

        move_dir = DIR_ALIASES.get(cmd_lower)
        if move_dir:
            if "it is pitch black" in low_out and self.current_room and self._dark_entry is None:
                self._dark_entry = (self.current_room, move_dir)
            elif self._dark_entry is not None:
                dark_room, dark_dir = self._dark_entry
                if move_dir == REVERSE_DIR.get(dark_dir) or "alas, you cannot go that way" in low_out:
                    self.memory.record_failure(dark_room, dark_dir)
                if not self.light_out or "alas, you cannot go that way" in low_out:
                    self._dark_entry = None
            self.last_move_dir = move_dir
        elif cmd_lower == "recall" and self._dark_entry is not None:
            dark_room, dark_dir = self._dark_entry
            self.memory.record_failure(dark_room, dark_dir)
            self._dark_entry = None
        self._sync_room_from_text(out, move_dir=move_dir)
        self._sync_contains_from_text(out, cmd_lower, self.current_room != prev_room)
        if self.current_room and not any(err in out for err in FAILURE_MARKERS) and "huh!?" not in low_out:
            if cmd_lower.startswith("teleport "):
                kw = cmd_lower.split(None, 1)[1].strip()
                self.memory.record_teleport(kw, self.current_room)
            elif cmd_lower == "recall":
                self.memory.record_teleport("midgaard", self.current_room)
        if re.search(r"the (?:gate|door) (?:is opened|opens) from the other side", low_out):
            self.memory.clear_failed_moves(self.current_room)

        if any(err in out for err in FAILURE_MARKERS) or (
            cmd_lower.startswith("buy ") and any(m in low_out for m in ("no money", "cannot afford", "don't have enough"))
        ):
            self.memory.record_failure(self.current_room, cmd)
            if move_dir and "alas, you cannot go that way" in low_out:
                self.ghost_exits += 1
            if cmd_lower.startswith("buy ") and any(m in low_out for m in ("no money", "cannot afford", "don't have enough")):
                self._recover_hunger_failed = True
                self._recover_hunger_cooldown = 12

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
                if "gold" in parsed:
                    self.gold = parsed["gold"]
        if "You are using:" in out:
            self.memory.data["latest_equipment"] = truncate(out)
            if "long sword" in low_out:
                self.has_long_sword = True
            if "teleporter" in low_out:
                self.has_teleporter = True
        if "You are carrying:" in out:
            self.memory.data["latest_inventory"] = truncate(out)
            self.bag_items = parse_inventory_items(out)
            self.has_teleporter = any("teleporter" in item.lower() for item in self.bag_items)
            if "long sword" in low_out:
                self.has_long_sword = True
        if (
            cmd_lower.startswith(("get ", "take "))
            and "teleporter" in low_out
            and not any(err in out for err in FAILURE_MARKERS)
        ):
            self.has_teleporter = True
        if (
            self.has_teleporter
            and cmd_lower.startswith(("drop ", "give ", "put "))
            and "teleporter" in cmd_lower
            and not any(err in out for err in FAILURE_MARKERS)
        ):
            self.has_teleporter = False
        if (cmd_lower == "recall" or cmd_lower.startswith("teleport")) and "huh!?" in low_out:
            self.has_teleporter = False
        if (dep_m := re.search(r"you deposit (\d+) coins\.", low_out)):
            amt = int(dep_m.group(1))
            self.bank_gold += amt
            self.gold = max(0, self.gold - amt)
            self._bank_checked_empty = False
            self.memory.data["bank_gold"] = self.bank_gold
        elif (wd_m := re.search(r"you withdraw (\d+) coins\.", low_out)):
            amt = int(wd_m.group(1))
            self.bank_gold = max(0, self.bank_gold - amt)
            self.gold += amt
            self.memory.data["bank_gold"] = self.bank_gold
            self._upgrade_withdraw_active = True
        elif "currently have no money deposited" in low_out:
            self.bank_gold = 0
            self.memory.data["bank_gold"] = 0
        elif (bal_m := re.search(r"(?:current balance is|balance is|have)\s+(\d+)\s+coins?", low_out)):
            self.bank_gold = int(bal_m.group(1))
            self.memory.data["bank_gold"] = self.bank_gold
        if "you now have a long sword" in low_out or (cmd_lower == "wield sword" and "you wield" in low_out):
            self.has_long_sword = True
            self._upgrade_withdraw_active = False
        if "you are dead!" in low_out:
            self.gold = 0
            self.has_teleporter = False
            self.bag_items = []
            self._upgrade_withdraw_active = False
            killer_lines = [
                ln.strip()
                for ln in out.splitlines()
                if ln.strip() and "you are dead" not in ln.lower() and not re.match(r"^\d+H\s+\d+M", ln.strip())
            ]
            death_event = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "room": pre_death_room or "Unknown",
                "cmd": cmd,
                "killer_hint": killer_lines[-1][:140] if killer_lines else "",
            }
            self.last_death = death_event
            self._death_this_act = True
            deaths = self.memory.data.setdefault("deaths", [])
            deaths.append(death_event)
            if len(deaths) > 20:
                del deaths[:-20]

        if cmd_lower.startswith("consider ") and " " in cmd_lower:
            target = cmd_lower.split(None, 1)[1].strip()
            safe = self.memory.record_consider(target, out, level=self.level)
            if safe and not any(target in s or s in target for s in self.memory.zero_xp_mobs()):
                self._just_considered_safe = target
            else:
                self._just_considered_safe = None
        else:
            self._just_considered_safe = None
        if cmd_lower.startswith("look ") and " " in cmd_lower:
            look_target = cmd_lower.split(None, 1)[1].strip()
            if (
                look_target not in DIR_ALIASES
                and not look_target.startswith("in ")
                and look_target not in {"sign", "board", "corpse", "fountain"}
                and not any(err in out for err in FAILURE_MARKERS)
                and len(out.strip()) >= 15
            ):
                norm_target = self.memory._normalize_mob_key(look_target)
                self._looked_npcs.add(look_target)
                self._looked_npcs.add(norm_target)
                if _policy_mod.is_protected_npc(norm_target, self):
                    self.memory.record_mob_role(norm_target, "peaceful", "neutral", summary=truncate(out, 120))
                elif _policy_mod.effective_mob_role(self, look_target) is None:
                    role, alignment = _llm_mod.classify_npc_role_apfel(norm_target, out)
                    if role != "unknown":
                        self.memory.record_mob_role(norm_target, role, alignment, summary=truncate(out, 120))
                        self.log_live(f"[NPC ROLE] {norm_target}: role={role}, alignment={alignment}")
        if (zones := parse_zones(out)):
            self.memory.update_zones(zones)
        if cmd_lower.startswith("read ") and self.current_room and out and not any(err in out for err in FAILURE_MARKERS):
            self.memory.record_snippet(self.current_room, f"{cmd}: {truncate(out, 160)}")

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

    def _satisfied_edge_reqs(self) -> set[str]:
        """Return ontology edge requirements satisfied by items currently in `bag_items`."""
        reqs: set[str] = set()
        if self.has_teleporter:
            reqs.add("teleporter")
        for item in self.bag_items:
            low = item.lower()
            if any(tok in low for tok in ("boat", "raft", "canoe", "skiff", "ferry")):
                reqs.add("boat")
            if "key" in low:
                reqs.add("key")
        return reqs

    def _goto_target(self, target: str) -> tuple[bool, str]:
        """Navigate along shortest mapped BFS path in MemoryStore; return (arrived, formatted_text)."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        reqs = self._satisfied_edge_reqs()
        found = self.memory.find_path(self.current_room or "", target, satisfied_reqs=reqs)
        if found is None:
            if not self.has_teleporter:
                return False, self._format_turn_result(f"No mapped path found to {target!r}.")
            if not self._can_reach_from_temple(target, reqs):
                return False, self._format_turn_result(f"No mapped path found to {target!r}.")
            self.act("recall")
            found = self.memory.find_path(self.current_room or "", target, satisfied_reqs=reqs)
            if found is None:
                return False, self._format_turn_result(f"No mapped path found to {target!r}.")
        matched_room, dirs = found
        if not dirs:
            return True, self._format_turn_result(f"Already at {matched_room}.")

        self.log_live(f"=== GOTO {target!r} -> {matched_room} ({','.join(dirs)}) ===")
        prev_macro = self._in_macro
        self._in_macro = True
        try:
            for step_dir in dirs:
                cur_mv = parse_score_stats(self.last_output).get("mv")
                if (cur_mv is not None and cur_mv <= 4) or "you are too exhausted" in self.last_output.lower():
                    return False, self._format_turn_result(
                        f"Stopped goto {target!r}: low movement ({cur_mv if cur_mv is not None else '?'}V).\n\n{self.last_output}"
                    )
                self.act(step_dir)
                if "you are too exhausted" in self.last_output.lower():
                    return False, self._format_turn_result(
                        f"Stopped goto {target!r}: exhausted at {step_dir!r}.\n\n{self.last_output}"
                    )
                self.auto_open_door_if_closed(step_dir)
                if re.search(r"the ([a-z-]+) seems to be closed\.", self.last_output, re.IGNORECASE):
                    self._mark_blocked_step(step_dir)
                    return False, self._format_turn_result(f"Stopped goto {target!r} at closed door {step_dir!r}.\n\n{self.last_output}")
                if is_in_combat(self.last_output):
                    return False, self._format_turn_result(f"Stopped goto {target!r} due to combat!\n\n{self.last_output}")
                if any(err in self.last_output for err in FAILURE_MARKERS):
                    self._mark_blocked_step(step_dir)
                    return False, self._format_turn_result(f"Stopped goto {target!r} at blocked step {step_dir!r}.\n\n{self.last_output}")
            arrived = target.lower() in (self.current_room or "").lower()
            return arrived, self._format_turn_result(f"Arrived at {self.current_room} via {','.join(dirs)}.\n\n{self.last_output}")
        finally:
            self._in_macro = prev_macro

    def _mark_blocked_step(self, step_dir: str, obstacle: str | None = None) -> None:
        assert self.memory is not None
        # Keep the mapped neighbor; failed/edge_meta blocks the route while the
        # lock/requirement is active, and retry/reopen works after TTL expiry.
        self.memory.record_failure(self.current_room, step_dir)
        lower_out = self.last_output.lower()
        if "need a boat" in lower_out:
            self.memory.record_edge_meta(self.current_room, step_dir, requires="boat")
        elif "locked" in lower_out:
            self.memory.record_edge_meta(self.current_room, step_dir, locked=True, requires="key", obstacle=obstacle)
        self.memory.save()

    def goto(self, target: str) -> str:
        """Navigate along shortest mapped BFS path in MemoryStore to a room matching target."""
        _, text = self._goto_target(target)
        return text

    def recover(self) -> str:
        """Solve thirst > hunger, then rest/sleep if HP or stamina is low."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        prev_macro = self._in_macro
        self._in_macro = True
        try:
            actions_taken = _skills_mod.NeedsRecoverySkill().execute(self)
        finally:
            self._in_macro = prev_macro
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

    def _can_reach_from_temple(self, target: str, reqs: set[str] | None = None) -> bool:
        """Return True if `target` is reachable from any mapped Temple Of Midgaard room."""
        if self.memory is None:
            return False
        if reqs is None:
            reqs = self._satisfied_edge_reqs()
        temple_rooms = [r for r in self.memory.data["rooms"] if "the temple of midgaard" in r.lower()]
        return any(
            self.memory.find_path(tr, target, satisfied_reqs=reqs) is not None
            for tr in temple_rooms
        )

    def _can_reach_room(self, fragment: str) -> bool:
        if self.memory is None:
            return False
        reqs = self._satisfied_edge_reqs()
        if self.memory.find_path(self.current_room or "", fragment, satisfied_reqs=reqs) is not None:
            return True
        return bool(self.has_teleporter and self._can_reach_from_temple(fragment, reqs))

    def _thirst_blocked(self) -> bool:
        if not self.thirsty:
            return False
        if self._recover_thirst_failed and self._recover_thirst_cooldown > 0:
            return True
        if self.water_status == "none" and not ("Temple Square" in (self.current_room or "")):
            if not self._has_mapped_room("temple square") or not self._can_reach_room("temple square"):
                return True
        return False

    def _hunger_blocked(self) -> bool:
        if not self.hungry or self.food_status != "none":
            return False
        if self._recover_hunger_failed and self._recover_hunger_cooldown > 0:
            return True
        if not ("The Bakery" in (self.current_room or "")):
            if not self._has_mapped_room("bakery") or not self._can_reach_room("bakery"):
                return True
        return False

    def _recovery_blocked(self) -> bool:
        if self.thirsty:
            return self._thirst_blocked()
        if self.hungry:
            return self._hunger_blocked()
        return False

    def _recovery_hint(self) -> str | None:
        room = self.current_room or ""
        if self.thirsty:
            if self._thirst_blocked():
                return None
            if "Temple Square" in room:
                return "Solve thirst -> use 'drink fountain'"
            if self._can_reach_room("temple square"):
                return "Solve thirst -> use 'recover'"
            return None
        if self.hungry:
            if self._hunger_blocked():
                return None
            if "The Bakery" in room:
                return "Solve hunger -> use 'buy 2 danish'"
            if self._can_reach_room("bakery"):
                return "Solve hunger -> use 'recover'"
            return None
        return None

    def _unknown_npc_keyword(self) -> str | None:
        return _policy_mod.unknown_npc_keyword(self)

    def _prioritized_hint(
        self,
        unexplored: list[str],
        path_hint: tuple[str, str] | None,
        stats: dict,
        failed: list[str],
    ) -> str | None:
        return _policy_mod.prioritized_hint(self, unexplored, path_hint, stats, failed)

    def _build_apfel_prompt(
        self,
        goal: str,
        recent: list[str],
        personality: str = "",
        sanitize: bool = True,
    ) -> str:
        return _policy_mod.build_apfel_prompt(self, goal, recent, personality=personality, sanitize=sanitize)

    def auto_open_door_if_closed(self, cmd: str) -> None:
        """If a movement command hit a closed door/gate/grate, open it and retry once."""
        assert self.memory is not None
        move_dir = DIR_ALIASES.get(cmd.strip().lower())
        if not move_dir:
            return
        m = re.search(r"the ([a-z-]+) seems to be closed\.", self.last_output, re.IGNORECASE)
        if not m:
            return
        door_noun = m.group(1).lower()
        open_cmd = f"open {door_noun} {move_dir}"
        failed_here = self.memory.effective_failed_commands(
            self.current_room or "", satisfied_reqs=self._satisfied_edge_reqs()
        )
        edge_meta = self.memory.get_edge_meta(self.current_room, move_dir)
        key_retry = "key" in self._satisfied_edge_reqs() and bool(edge_meta.get("locked"))
        if open_cmd in failed_here and not key_retry:
            self._mark_blocked_step(move_dir, obstacle=door_noun)
            return
        self.act(open_cmd)
        if "Okay." in self.last_output:
            self.act(move_dir)
        elif "locked" in self.last_output.lower() and "key" in self._satisfied_edge_reqs():
            unlock_cmd = f"unlock {door_noun} {move_dir}"
            if unlock_cmd not in failed_here:
                self.act(unlock_cmd)
                if any(tok in self.last_output.lower() for tok in ("*click*", "okay.", "unlock")):
                    self.act(open_cmd)
                    if "Okay." in self.last_output:
                        self.act(move_dir)
                        return
                self.memory.record_failure(self.current_room, unlock_cmd)
            self.memory.record_failure(self.current_room, open_cmd)
            self._mark_blocked_step(move_dir, obstacle=door_noun)
        else:
            self.memory.record_failure(self.current_room, open_cmd)
            self._mark_blocked_step(move_dir, obstacle=door_noun)

    @staticmethod
    def _extract_hint_command(hint: str | None) -> str | None:
        return _policy_mod.extract_hint_command(hint)

    def _current_hint(self) -> str | None:
        assert self.memory is not None
        room_info = self.memory.data["rooms"].get(self.current_room or "", {})
        reqs = self._satisfied_edge_reqs()
        unexplored = self.memory.unexplored_exits(self.current_room, satisfied_reqs=reqs)
        failed = self.memory.effective_failed_commands(self.current_room or "", satisfied_reqs=reqs)
        path_hint = self.memory.next_step_to_unexplored(self.current_room or "", satisfied_reqs=reqs)
        stats = parse_score_stats(self.last_output)
        return self._prioritized_hint(unexplored, path_hint, stats, failed)

    def autopilot(
        self,
        goal: str,
        turns: int = 5,
        stop_hp: int = 8,
        personality: str = "",
        hint_only: bool = False,
        enable_advisor: bool = False,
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
        rooms_start = len(self.memory.data["rooms"])
        hp_start = parse_score_stats(self.last_output).get("hp")
        hp_end = hp_start
        xp_gain = 0
        gold_gain = 0
        kills = 0
        steps_since_progress = 0
        advisor_cmd: str | None = None

        for step in range(1, max_turns + 1):
            rooms_before_step = len(self.memory.data["rooms"])
            xp_before_step = xp_gain
            gold_before_step = gold_gain
            override_cmd = advisor_cmd or self._pop_override_command()
            advisor_cmd = None
            if override_cmd is not None:
                hint_line = None
                hint_cmd = None
                cmd = override_cmd
                thought = "dashboard manual override"
                note = ""
            else:
                hint_line = self._current_hint()
                hint_cmd = self._extract_hint_command(hint_line)
                guardrail = (
                    hint_cmd in ("flee", "wake", "stand", "recall", "recover")
                    or (hint_cmd or "").lower().startswith(("consider ", "open ", "unlock ", "goto "))
                    or (hint_line or "").startswith("Follow path ->")
                    or (self.position == "sleeping" and hint_cmd in ("wait", "score"))
                )
                if guardrail or (hint_only and hint_cmd is not None):
                    cmd = hint_cmd
                    tag_prefix = "guardrail" if guardrail and not hint_only else "hint-only"
                    thought = f"{tag_prefix}: {hint_line}"
                    note = ""
                else:
                    if apfel_bin is None:
                        apfel_bin = _llm_mod.find_apfel_bin()
                    prompt = self._build_apfel_prompt(goal, recent, personality=self.personality)
                    try:
                        thought, cmd, note = _llm_mod.ask_apfel_cli(prompt, apfel_bin=apfel_bin)
                    except RuntimeError as exc:
                        self.log_live(f"[APFEL #{step}] hint={hint_line!r} | error={exc}")
                        stop_reason = f"apfel error: {exc}"
                        break
                    translated_cmd = _policy_mod.translate_llm_command(cmd)
                    if translated_cmd is not None:
                        thought = f"(translated natural cmd: {cmd}; {thought})"
                        cmd, note = translated_cmd, ""
                    elif (blocked_cmd := _policy_mod.guard_teleporter_command(self, cmd, hint_cmd)) is not None:
                        thought = f"(blocked teleporter cmd: {cmd}; {thought})"
                        cmd, note = blocked_cmd, ""
                    elif (blocked_cmd := _policy_mod.guard_invalid_command(self, cmd, hint_cmd)) is not None:
                        thought = f"(blocked invalid cmd: {cmd}; {thought})"
                        cmd, note = blocked_cmd, ""
                    elif (blocked_cmd := _policy_mod.guard_invalid_move(self, cmd, hint_cmd)) is not None:
                        thought = f"(blocked invalid move: {cmd}; {thought})"
                        cmd, note = blocked_cmd, ""
                    elif (blocked_cmd := _policy_mod.guard_unneeded_consumption(self, cmd, hint_cmd)) is not None:
                        thought = f"(blocked unneeded consumption: {cmd}; {thought})"
                        cmd, note = blocked_cmd, ""
            if hint_cmd is not None:
                hint_total += 1
                cmd_norm = cmd.strip().lower()
                if cmd_norm == hint_cmd.lower() or ("'kick' or 'wait'" in (hint_line or "") and cmd_norm in ("kick", "wait")):
                    hint_followed += 1
            room_before = self.current_room
            tag = "[OVERRIDE" if override_cmd is not None else "[APFEL"
            self.log_live(f"{tag} #{step}] hint={hint_line!r} | cmd={cmd!r} | thought={thought}")
            self.act(cmd, note=note)
            self.auto_open_door_if_closed(cmd)
            step_stats = parse_score_stats(self.last_output)
            self.log_gameplay_step({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "version": self.code_version,
                "step": step,
                "goal": goal,
                "room": room_before,
                "room_after": self.current_room,
                "hint": hint_line,
                "cmd": cmd,
                "thought": thought,
                "hp": step_stats.get("hp"),
                "mv": step_stats.get("mv"),
                "output": truncate(self.last_output, 800),
                **({"death": self.last_death} if self._death_this_act and self.last_death is not None else {}),
            })
            trace.append(f"{step}. {cmd} -> {self.current_room or '?'} ({thought})")
            recent.append(f"{cmd} -> {truncate(self.last_output, 100)}")

            xp_m = re.search(
                r"^(?:The\s+)?(.+?)\s+is dead!\s+R\.I\.P\.\s+You receive (\d+|one lousy|no) experience points?\.",
                self.last_output,
                re.MULTILINE,
            )
            if xp_m:
                kills += 1
                raw_xp = xp_m.group(2)
                xp_gain += 1 if raw_xp == "one lousy" else (0 if raw_xp == "no" else int(raw_xp))
            for gm in re.finditer(r"There were (\d+) coins\.", self.last_output):
                gold_gain += int(gm.group(1))

            made_progress = (
                len(self.memory.data["rooms"]) > rooms_before_step
                or xp_gain > xp_before_step
                or gold_gain > gold_before_step
            )
            steps_since_progress = 0 if made_progress else steps_since_progress + 1
            if enable_advisor and not hint_only and _advisor_mod.should_advise(steps_since_progress) and step < max_turns:
                if apfel_bin is None:
                    apfel_bin = _llm_mod.find_apfel_bin()
                new_goal, next_cmd, adv_reason = _advisor_mod.advise_goal_apfel(
                    self, goal, trace[-6:], apfel_bin=apfel_bin
                )
                if new_goal != goal or next_cmd:
                    self.log_live(f"[ADVISOR #{step}] reason={adv_reason!r} | goal={new_goal!r} | cmd={next_cmd!r}")
                goal = new_goal
                advisor_cmd = next_cmd
                steps_since_progress = 0

            if "You are dead!" in self.last_output:
                stop_reason = "player died"
                break
            hp = parse_score_stats(self.last_output).get("hp")
            if hp is not None:
                hp_end = hp
            if hp is not None and hp <= stop_hp:
                stop_reason = f"low HP ({hp} <= {stop_hp})"
                break

        rooms_gained = len(self.memory.data["rooms"]) - rooms_start
        hp_delta = f"{hp_start}->{hp_end}" if hp_start is not None and hp_end is not None else f"{hp_end if hp_end is not None else '?'}"
        stats_line = f"Stats: HP {hp_delta} | XP +{xp_gain} | Gold +{gold_gain} | Kills: {kills} | New rooms: +{rooms_gained}"
        adherence = (
            f"HINT adherence: {hint_followed}/{hint_total} ({round(100 * hint_followed / hint_total)}%)"
            if hint_total
            else "HINT adherence: n/a (0 hints)"
        )
        self.log_live(f"=== AUTOPILOT END ({stop_reason} | {adherence} | {stats_line}) ===")
        return (
            f"[AUTOPILOT] Stopped: {stop_reason} | {adherence}\n"
            f"{stats_line}\n"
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
        unexplored = self.memory.unexplored_exits(self.current_room)
        header = (
            f"[STATE] Room: {self.current_room or 'Unknown'} | "
            f"Exits: {','.join(exits) or '-'} | "
            f"Unexplored: {','.join(unexplored) or 'none'} | "
            f"Needs: {self._needs_label()} | "
            f"Known rooms: {len(self.memory.data['rooms'])}"
        )
        return f"{header}\n\n{server_text}"
