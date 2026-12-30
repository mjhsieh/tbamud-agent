"""Stateful MUD session engine (Telnet, MemoryStore, policy hints, recovery, autopilot)."""

from __future__ import annotations

import pathlib
import re
import time
from typing import Any

from mud_lib import advisor as _advisor_mod
from mud_lib import fewshot as _fewshot_mod
from mud_lib import llm as _llm_mod
from mud_lib import policy as _policy_mod
from mud_lib import skills as _skills_mod
from mud_lib.memory import MemoryStore
from mud_lib.parser import (
    DIR_ALIASES,
    REVERSE_DIR,
    is_in_combat,
    parse_equipment_items,
    parse_equipment_slots,
    parse_identify_output,
    parse_inventory_items,
    parse_room,
    parse_score_stats,
    parse_value_output,
    parse_zones,
    truncate,
)
from mud_lib.session_logging import (  # noqa: F401
    AGENT_DIR,
    DEFAULT_JSONL_BACKUPS,
    DEFAULT_LOG_BACKUPS,
    DEFAULT_MAX_JSONL_BYTES,
    DEFAULT_MAX_LOG_BYTES,
    REPO_ROOT,
    SessionLoggingMixin,
    _MODULE_MTIMES,
    _get_code_version,
    _reload_if_changed,
    rotate_file_if_needed,
)
from mud_lib.session_nav import SessionNavMixin
from mud_lib.session_state import FAILURE_MARKERS, SessionStateMixin
from mud_lib.skills import _EDIBLE_KEYWORDS, _find_edible_keyword  # noqa: F401
from mud_lib.telnet import TelnetClient, login_tbamud


class MudSession(SessionLoggingMixin, SessionStateMixin, SessionNavMixin):
    """Holds the active Telnet connection, MemoryStore, and live.log writer."""

    def __init__(
        self,
        runs_dir: pathlib.Path | None = None,
        max_log_bytes: int = DEFAULT_MAX_LOG_BYTES,
        log_backups: int = DEFAULT_LOG_BACKUPS,
        code_version: str | None = None,
        max_jsonl_bytes: int = DEFAULT_MAX_JSONL_BYTES,
        jsonl_backups: int = DEFAULT_JSONL_BACKUPS,
        api_url: str = _llm_mod.DEFAULT_API_URL,
        model: str = _llm_mod.DEFAULT_MODEL,
        apfel_cli: bool = False,
    ):
        self.runs_dir = runs_dir or (AGENT_DIR / "runs")
        self.api_url = api_url
        self.model = model
        self.apfel_cli = apfel_cli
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
        self.room_clues: list[str] = []
        self.recent_rooms: list[str] = []
        self.room_visit_counts: dict[str, int] = {}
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
        self.eq_items: list[str] = []
        self.eq_slots: dict[str, dict[str, str]] = {}
        self.eq_checked: bool = False
        self.has_wielded_weapon: bool = False
        self.auto_loot: bool = False
        self.auto_gold: bool = False
        self.auto_sac: bool = False
        self.toggles_checked: bool = False
        self._toggles_pending: bool = False
        self.loot_equip_pending: bool = False
        self._wear_all_checked: bool = False
        self.identified_items: dict[str, dict[str, Any]] = {}
        self.item_values: dict[str, int] = {}
        self.worthless_items: list[str] = []
        self.has_teleporter: bool = False
        self.practice_pending: bool = False
        self.has_kick: bool = True
        self.gold: int = 0
        self.bank_gold: int = 0
        self._bank_checked_empty: bool = False
        self.has_long_sword: bool = False
        self.current_goal: str = ""
        self._upgrade_withdraw_active: bool = False
        self._post_death_teleporter_checked: bool = False
        self._post_death_bank_checked: bool = False
        self._fewshot_index: Any = None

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
            self._toggles_pending = True
            self._kickoff_state()
            self.memory.save()
            return self._format_turn_result(opening)
        except Exception:
            self.close_quietly()
            raise

    def _kickoff_state(self) -> None:
        """Populate level, max_hp/max_mv, position, food, water, and eq on connect."""
        opening = self.last_output
        for cmd in ("score", "inventory", "equipment"):
            self.act(cmd, debounce=0.35)
        self.last_output = opening

    def needs_post_death_recovery(self) -> bool:
        """Return True when player died or has almost-empty inventory + equipment."""
        if self.has_wielded_weapon:
            return False
        return bool(
            self._death_this_act
            or (self.eq_checked and len(self.eq_items) <= 2 and len(self.bag_items) <= 2)
        )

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
        elif cmd_lower.startswith(("sell ", "sac ", "junk ", "drop ", "eat ")):
            if any(m in low_out for m in ("don't seem to have", "do not seem to have", "you don't have", "you do not have")):
                self.bag_items = []
            elif "does not seem interested" not in low_out:
                self.bag_full = False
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
        if move_dir and prev_room and self.current_room and self.current_room != prev_room:
            too_high_req: str | None = None
            if (zcard := self.memory.find_zone_card(self.current_room)) is not None:
                lvl_m = re.match(r"^\s*(\d+)", str(zcard.get("levels", "")))
                if lvl_m and int(lvl_m.group(1)) > int(self.level) + 2:
                    too_high_req = f"level_{int(lvl_m.group(1))}"
            if too_high_req is None and "this zone is above your recommended level" in low_out:
                too_high_req = f"level_{int(self.level) + 3}"
            if too_high_req is not None:
                self.memory.record_failure(prev_room, move_dir)
                self.memory.record_edge_meta(prev_room, move_dir, requires=too_high_req)
            dst_exits = {
                DIR_ALIASES.get(str(e).strip().lower(), str(e).strip().lower())
                for e in self.memory.data.get("rooms", {}).get(self.current_room, {}).get("exits", [])
            }
            rev_dir = REVERSE_DIR.get(move_dir)
            if (rev_dir and dst_exits and rev_dir not in dst_exits) or any(
                tok in low_out for tok in ("and you fall", "impossible to force", "too slippery to climb")
            ):
                self.memory.record_edge_meta(prev_room, move_dir, one_way=True)
                src_title = prev_room.split(" | ", 1)[0].strip()
                self.memory.record_snippet(self.current_room, f"one-way drop from {src_title} ({move_dir})")
        if "you feel very sick" in low_out or "you are poisoned" in low_out:
            attackers = re.findall(
                r"(?:the |a |an )?([a-z][a-z\s'-]{1,25}) (?:bites|stings|poisons|hits|scratches) you",
                low_out,
            )
            attacker = attackers[-1].strip() if attackers else "mob"
            self.memory.record_snippet(self.current_room, f"poison hazard: {attacker}")
            self.memory.record_zone_hazard(self.current_room, f"{attacker} can poison")
        if self.current_room and not any(err in out for err in FAILURE_MARKERS) and "huh!?" not in low_out:
            if cmd_lower.startswith("teleport "):
                kw = cmd_lower.split(None, 1)[1].strip()
                self.memory.record_teleport(kw, self.current_room)
            elif cmd_lower == "recall":
                self.memory.record_teleport("midgaard", self.current_room)
        if re.search(r"the (?:gate|door) (?:is opened|opens) from the other side", low_out):
            self.memory.clear_failed_moves(self.current_room)

        if any(err in out for err in FAILURE_MARKERS) or (
            cmd_lower.startswith("buy ") and any(m in low_out for m in ("no money", "cannot afford", "don't have enough", "no credit"))
        ):
            self.memory.record_failure(self.current_room, cmd)
            if move_dir:
                if "alas, you cannot go that way" in low_out:
                    self.ghost_exits += 1
                elif "need a boat" in low_out:
                    self.memory.record_edge_meta(self.current_room, move_dir, requires="boat")
                elif "locked" in low_out:
                    is_city_gate = "gate of midgaard" in (self.current_room or "").lower()
                    self.memory.record_edge_meta(
                        self.current_room,
                        move_dir,
                        locked=True,
                        requires=None if is_city_gate else "key",
                    )
            if cmd_lower.startswith("buy ") and any(m in low_out for m in ("no money", "cannot afford", "don't have enough", "no credit")):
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
            self.eq_items = parse_equipment_items(out)
            self.eq_slots = parse_equipment_slots(self.eq_items)
            self.eq_checked = True
            self.has_wielded_weapon = any("<wielded>" in item.lower() for item in self.eq_items)
            if "long sword" in low_out:
                self.has_long_sword = True
            if "teleporter" in low_out:
                self.has_teleporter = True
        if (self.current_room or "").startswith("The Reading Room"):
            self._post_death_teleporter_checked = True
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
            self._bank_checked_empty = True
            self._post_death_bank_checked = True
            self.memory.data["bank_gold"] = 0
        elif (bal_m := re.search(r"(?:current balance is|balance is|have)\s+(\d+)\s+coins?", low_out)):
            self.bank_gold = int(bal_m.group(1))
            self._post_death_bank_checked = True
            if self.bank_gold == 0:
                self._bank_checked_empty = True
            self.memory.data["bank_gold"] = self.bank_gold
        if "autoloot:" in low_out:
            self.toggles_checked = True
            self.auto_loot = "autoloot: on" in low_out
            self.auto_gold = "autogold: on" in low_out
            self.auto_sac = "autosac: on" in low_out
        if "autoloot enabled" in low_out or "autoloot on" in low_out:
            self.auto_loot = True
        elif "autoloot disabled" in low_out or "autoloot off" in low_out:
            self.auto_loot = False
        if "autogold enabled" in low_out or "autogold on" in low_out:
            self.auto_gold = True
        elif "autogold disabled" in low_out or "autogold off" in low_out:
            self.auto_gold = False
        if any(tok in low_out for tok in ("autosacrifice enabled", "autosac enabled", "autosac on")):
            self.auto_sac = True
        elif any(tok in low_out for tok in ("autosacrifice disabled", "autosac disabled", "autosac off")):
            self.auto_sac = False
        if "you wield " in low_out and (wield_m := re.search(r"you wield ([^.\n]+)\.", low_out)):
            self.has_wielded_weapon = True
            wielded_item = wield_m.group(1).strip()
            self.eq_items.append(f"<wielded> {wielded_item}")
            self.eq_slots = parse_equipment_slots(self.eq_items)
            for idx, item in enumerate(self.bag_items):
                if wielded_item in item.lower() or item.lower() in wielded_item:
                    self.bag_items.pop(idx)
                    break
        for wear_m in re.finditer(r"you wear ([^.\n]+?)(?:\s+(on|around|about)\s+(?:your\s+)?([^.\n]+))?\.", low_out):
            worn_item = wear_m.group(1).strip()
            prep = wear_m.group(2)
            part = wear_m.group(3)
            slot_tag = f"<worn {prep} {part}>" if prep and part else "<worn>"
            self.eq_items.append(f"{slot_tag} {worn_item}")
            self.eq_slots = parse_equipment_slots(self.eq_items)
            for idx, item in enumerate(self.bag_items):
                if worn_item in item.lower() or item.lower() in worn_item:
                    self.bag_items.pop(idx)
                    break
        if cmd_lower.startswith(("sell ", "sac ", "junk ", "drop ", "eat ")) and " " in cmd_lower and not any(err in out for err in FAILURE_MARKERS):
            rem_kw = cmd_lower.split(None, 1)[1].strip()
            for idx, item in enumerate(self.bag_items):
                if rem_kw in item.lower():
                    self.bag_items.pop(idx)
                    break
        if cmd_lower.startswith("hold ") and (
            hold_m := re.search(r"you (?:light|hold) ([^.\n]+?)(?: and hold it)?\.", low_out)
        ):
            held_item = hold_m.group(1).strip()
            is_light = "you light " in low_out or any(
                lk in held_item for lk in ("jar", "lantern", "torch", "candle", "light")
            )
            slot_tag = "<used as light>" if is_light else "<held>"
            self.eq_items = [ln for ln in self.eq_items if slot_tag not in ln.lower()]
            self.eq_items.append(f"{slot_tag} {held_item}")
            self.eq_slots = parse_equipment_slots(self.eq_items)
            if is_light:
                self.light_out = False
            for idx, item in enumerate(self.bag_items):
                if held_item in item.lower() or item.lower() in held_item:
                    self.bag_items.pop(idx)
                    break
        if cmd_lower.startswith("remove ") and ("you stop using " in low_out or "you don't seem to be using" in low_out):
            rem_kw = cmd_lower.split(None, 1)[1].strip()
            if (stop_m := re.search(r"you stop using ([^.\n]+)\.", low_out)):
                stopped_item = stop_m.group(1).strip()
                if stopped_item and all(stopped_item not in b.lower() for b in self.bag_items):
                    self.bag_items.append(stopped_item)
            self.eq_items = [ln for ln in self.eq_items if rem_kw not in ln.lower()]
            self.eq_slots = parse_equipment_slots(self.eq_items)
            self.has_wielded_weapon = any("<wielded>" in ln.lower() for ln in self.eq_items)
        if cmd_lower.startswith("identify ") and " " in cmd_lower:
            id_kw = cmd_lower.split(None, 1)[1].strip()
            if (id_info := parse_identify_output(out)) is not None:
                self.identified_items[id_kw] = id_info
        if cmd_lower.startswith("recite ") and len(cmd_lower.split()) >= 3:
            id_kw = cmd_lower.split()[-1].strip()
            if (id_info := parse_identify_output(out)) is not None:
                self.identified_items[id_kw] = id_info
        if cmd_lower.startswith("value ") and " " in cmd_lower:
            val_kw = cmd_lower.split(None, 1)[1].strip()
            if (val_coins := parse_value_output(out)) is not None:
                self.item_values[val_kw] = val_coins
        if (cost_m := re.search(r"that costs just (\d+) coins\.", low_out)):
            self.gold = max(0, self.gold - int(cost_m.group(1)))
        if (bought_m := re.search(r"you now have ([^.\n]+)\.", low_out)):
            bought_item = bought_m.group(1).strip()
            if bought_item and all(bought_item not in b.lower() for b in self.bag_items):
                self.bag_items.append(bought_item)
        if "you now have a long sword" in low_out or (cmd_lower == "wield sword" and "you wield" in low_out):
            self.has_long_sword = True
            self._upgrade_withdraw_active = False
        if "you are dead!" in low_out:
            self.gold = 0
            self.has_teleporter = False
            self.has_long_sword = False
            self.has_wielded_weapon = False
            self.eq_items = []
            self.eq_slots = {}
            self.item_values = {}
            self.eq_checked = True
            self.bag_items = []
            self._upgrade_withdraw_active = False
            self._post_death_teleporter_checked = False
            self._post_death_bank_checked = False
            death_text = out.split("You are dead!", 1)[0]
            killer_lines = [
                ln.strip()
                for ln in death_text.splitlines()
                if ln.strip() and not re.match(r"^\d+H\s+\d+M", ln.strip())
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
        elif (
            cmd_lower.startswith("look ")
            and " " in cmd_lower
            and self._just_considered_safe
            and cmd_lower.split(None, 1)[1].strip() == self._just_considered_safe.lower()
            and not any(err in out for err in FAILURE_MARKERS)
            and "leaves " not in low_out
        ):
            pass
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
                    role, alignment = _llm_mod.classify_npc_role_apfel(
                        norm_target,
                        out,
                        api_url=self.api_url,
                        model=self.model,
                        apfel_cli=self.apfel_cli,
                    )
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

    def _unknown_npc_keyword(self) -> str | None:
        return _policy_mod.unknown_npc_keyword(self)

    def _prioritized_hint(
        self,
        unexplored: list[str],
        path_hint: tuple[str, str] | None,
        stats: dict,
        failed: list[str],
        goal: str = "",
    ) -> str | None:
        return _policy_mod.prioritized_hint(
            self, unexplored, path_hint, stats, failed, goal=goal or self.current_goal
        )

    def _build_apfel_prompt(
        self,
        goal: str,
        recent: list[str],
        personality: str = "",
        sanitize: bool = True,
        use_examples: bool = False,
        rich_context: bool = False,
    ) -> str:
        self.current_goal = goal
        if use_examples and self._fewshot_index is None:
            self._fewshot_index = _fewshot_mod.FewShotIndex.from_runs_dir(self.runs_dir)
        return _policy_mod.build_apfel_prompt(
            self,
            goal,
            recent,
            personality=personality,
            sanitize=sanitize,
            use_examples=use_examples,
            fewshot_index=self._fewshot_index,
            rich_context=rich_context,
        )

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
        api_url: str | None = None,
        model: str | None = None,
        apfel_cli: bool | None = None,
    ) -> str:
        """Delegate N tactical turns to Ollama/OpenAI (default) or local apfel CLI, pausing early on low HP or death."""
        if self.client is None or self.memory is None:
            raise RuntimeError("Not connected. Call mud_connect first.")
        if personality.strip():
            self.personality = personality.strip()
        use_apfel_cli = self.apfel_cli if apfel_cli is None else apfel_cli
        use_api_url = self.api_url if api_url is None else api_url
        use_model = self.model if model is None else model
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
                if (resolved := _policy_mod.resolve_guardrail_command(self, hint_line, hint_cmd, hint_only=hint_only)) is not None:
                    cmd, thought = resolved
                    note = ""
                else:
                    prompt = self._build_apfel_prompt(
                        goal,
                        recent,
                        personality=self.personality,
                        sanitize=use_apfel_cli,
                        use_examples=not use_apfel_cli,
                        rich_context=not use_apfel_cli,
                    )
                    try:
                        if use_apfel_cli or not use_api_url:
                            if apfel_bin is None:
                                apfel_bin = _llm_mod.find_apfel_bin()
                            thought, cmd, note = _llm_mod.ask_apfel_cli(prompt, apfel_bin=apfel_bin)
                        else:
                            thought, cmd, note = _llm_mod.ask_openai(use_api_url, use_model, prompt)
                    except (RuntimeError, OSError) as exc:
                        self.log_live(f"[APFEL #{step}] hint={hint_line!r} | error={exc}")
                        if "guardrail" in str(exc).lower():
                            self.log_live(f"[APFEL GUARDRAIL PROMPT #{step}]\n{prompt}")
                        stop_reason = f"llm error: {exc}" if not use_apfel_cli else f"apfel error: {exc}"
                        break
                    cmd, thought, note = _policy_mod.apply_post_llm_guards(self, cmd, thought, note, hint_cmd)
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
