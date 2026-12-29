"""State synchronization mixin for MudSession (room, contains, light, position, needs)."""

from __future__ import annotations

import re

from mud_lib.parser import (
    REVERSE_DIR,
    parse_room,
    parse_room_clues,
    parse_room_details,
    parse_room_items,
    parse_score_stats,
)
from mud_lib.skills import _find_edible_keyword

FAILURE_MARKERS = (
    "Alas, you cannot go that way",
    "You do not see that here",
    "You see nothing special.",
    "They aren't here",
    "Consider killing who?",
    "You don't seem to have",
    "You don't seem to be using",
    "It seems to be locked",
    "It is locked",
    "The grate seems to be closed",
    "You need a boat to go there",
    "Entrance is Prohibited",
    "blocks your way",
    "is not a container",
    "Sorry, but you cannot do that here",
    "I only buy ",
    "Huh?!",
)


class SessionStateMixin:
    """Server-output state synchronization helpers for MudSession."""

    def _sync_contains_from_text(self, text: str, cmd_lower: str, room_changed: bool) -> None:
        """Maintain structured `contains` state for current-room ground items and corpses."""
        low = text.lower()
        if room_changed:
            self.room_items = parse_room_items(text)
            self.room_clues = parse_room_clues(text)
            self.unlooted_corpses = 0
            self.empty_corpses = 0
            self.corpse_loot_done = False
            self.corpse_sac_done = False
        elif parse_room(text)[0]:
            self.room_items = parse_room_items(text)
            for clue in parse_room_clues(text):
                if clue not in self.room_clues:
                    self.room_clues.append(clue)

        for gm in re.finditer(r"you get ([^.\n]+) from (?:the )?corpse of ", text, re.IGNORECASE):
            got_item = gm.group(1).strip().lower()
            if "coin" not in got_item and _find_edible_keyword(got_item) is None:
                self.loot_equip_pending = True

        if re.search(r"is dead!\s+r\.i\.p\.", low):
            if getattr(self, "auto_loot", False):
                self.corpse_loot_done = True
            else:
                self.unlooted_corpses += 1
                self.corpse_loot_done = False
                self.corpse_sac_done = False
        if "you sacrifice the corpse" in low or "your sacrifice to the gods is rewarded" in low:
            self.unlooted_corpses = 0
            self.empty_corpses = 0
            self.corpse_loot_done = True
            self.corpse_sac_done = True
        if cmd_lower == "get all corpse":
            self.unlooted_corpses = 0
            self.corpse_loot_done = True
            if "seems to be empty" in low and not getattr(self, "auto_sac", False):
                self.empty_corpses = max(self.empty_corpses, 1)
                self.corpse_sac_done = False
        elif cmd_lower == "wear all":
            self.loot_equip_pending = False
            self._wear_all_checked = True
        elif cmd_lower == "sac corpse":
            self.empty_corpses = 0
            self.unlooted_corpses = 0
            self.corpse_sac_done = True
        elif cmd_lower.startswith("sac ") and any(
            tok in low for tok in ("sacrifice", "gods ignore", "rewarded with", "it doesn't seem to be here")
        ):
            sac_kw = cmd_lower.split(None, 1)[1].strip()
            self.worthless_items = [w for w in self.worthless_items if w != sac_kw]
        elif cmd_lower.startswith("drop ") and "you drop " in low:
            drop_kw = cmd_lower.split(None, 1)[1].strip()
            if drop_kw and getattr(self, "item_values", {}).get(drop_kw) == 0 and drop_kw not in self.worthless_items:
                self.worthless_items.append(drop_kw)
        elif cmd_lower.startswith("sell ") and "that thing is worthless!" in low:
            sell_kw = cmd_lower.split(None, 1)[1].strip()
            if sell_kw and sell_kw not in self.worthless_items:
                self.worthless_items.append(sell_kw)
        elif cmd_lower.startswith("read "):
            read_kw = cmd_lower.split(None, 1)[1].strip()
            self.room_clues = [c for c in self.room_clues if c != read_kw]
        elif "the corpse of" in low and "seems to be empty" in low and not getattr(self, "auto_sac", False):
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
            if new_room != self.current_room:
                recent = getattr(self, "recent_rooms", None)
                if isinstance(recent, list):
                    recent.append(new_room)
                    if len(recent) > 20:
                        del recent[:-20]
                counts = getattr(self, "room_visit_counts", None)
                if isinstance(counts, dict):
                    counts[new_room] = counts.get(new_room, 0) + 1
            self.current_room = new_room
