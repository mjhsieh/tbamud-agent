"""Navigation, recovery, and door/key handling mixin for MudSession."""

from __future__ import annotations

import re

from mud_lib import skills as _skills_mod
from mud_lib.parser import DIR_ALIASES, is_in_combat, parse_score_stats
from mud_lib.session_state import FAILURE_MARKERS


class SessionNavMixin:
    """BFS routing, recovery helpers, and closed/locked door handling for MudSession."""

    def _satisfied_edge_reqs(self) -> set[str]:
        """Return ontology edge requirements satisfied by items currently in `bag_items`."""
        reqs: set[str] = {f"level_{lvl}" for lvl in range(1, int(getattr(self, "level", 1)) + 1)}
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
            is_city_gate = "gate of midgaard" in (self.current_room or "").lower()
            self.memory.record_edge_meta(
                self.current_room,
                step_dir,
                locked=True,
                requires=None if is_city_gate else "key",
                obstacle=obstacle,
            )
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
