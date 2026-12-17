"""Persistent world-graph, BFS pathing, and mob-XP memory store."""

from __future__ import annotations

import collections
import json
import pathlib
import time


class MemoryStore:
    """Persistent long-term map + learned facts stored as JSON."""

    def __init__(self, path: pathlib.Path, ttl_hours: float = 24.0):
        self.path = path
        self.ttl_seconds = max(0.0, ttl_hours) * 3600.0
        self.data = {
            "latest_score": "Not checked yet (run 'score' early to check level, XP, and gold).",
            "rooms": {},
            "notes": [],
            "mob_xp": {},
            "mob_consider": {},
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: loaded[k] for k in self.data if k in loaded})
                    if any(info.get("exits") and not k.endswith("]") for k, info in self.data["rooms"].items()):
                        self.data["rooms"] = {}
                    self._normalize_and_prune()
            except (OSError, json.JSONDecodeError):
                pass

    def _normalize_and_prune(self):
        now = time.time()
        cutoff = (now - self.ttl_seconds) if self.ttl_seconds > 0 else None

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

    SAFE_CONSIDER = (
        "now where did that chicken go",
        "kill it with a needle",
        "easy.",
        "fairly easy",
        "the perfect match",
    )
    UNSAFE_CONSIDER = (
        "need some luck",
        "need a lot of luck",
        "feel lucky, punk",
        "you are mad",
    )

    def record_consider(self, target: str, verdict_text: str, level: int = 1) -> bool | None:
        clean = " ".join(target.strip().lower().split())
        if "." in clean and clean.split(".", 1)[0].isdigit():
            clean = clean.split(".", 1)[1]
        lower = verdict_text.lower()
        safe: bool | None = None
        if any(m in lower for m in self.SAFE_CONSIDER):
            safe = True
        elif any(m in lower for m in self.UNSAFE_CONSIDER):
            safe = False
        if clean and safe is not None:
            self.data.setdefault("mob_consider", {})[clean] = {
                "verdict": verdict_text.splitlines()[0].strip()[:80],
                "safe": safe,
                "level": int(level),
            }
        return safe

    def is_mob_safe(self, target: str, level: int = 1) -> bool | None:
        clean = " ".join(target.strip().lower().split())
        entry = self.data.get("mob_consider", {}).get(clean)
        if not entry:
            return None
        if entry["safe"]:
            return True
        # Re-evaluate unsafe mobs after leveling up.
        if level > int(entry.get("level", 1)):
            return None
        return False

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
