"""Persistent world-graph, BFS pathing, and mob-XP memory store."""

from __future__ import annotations

import collections
import hashlib
import json
import os
import pathlib
import shutil
import time

from mud_lib.parser import DIR_ALIASES


DEFAULT_ZONE_CARDS: dict[str, dict] = {
    "midgaard": {
        "name": "Midgaard",
        "levels": "1-8",
        "entry": "recall (requires teleporter)",
        "keywords": ["midgaard", "temple", "market square", "main street", "common square", "poor alley", "alley", "wall road", "emerald avenue", "park road", "promenade", "penny lane", "elm street", "bakery", "weapon shop", "pet shop", "armory", "general store", "magic shop", "swordsmen", "thieves", "clerics", "mages", "levee", "grunting boar", "grubby inn", "mayor", "warehouse"],
        "services": ["Temple Square (fountain)", "Bakery (danish)", "Weapon Shop", "Armory", "General Store", "Pet Shop", "Donation Room", "Guild Of Swordsmen (practice)"],
        "hazards": ["cityguards/peacekeepers assist citizens", "East Gate locks at night", "water south of Levee needs a boat"],
    },
    "newbie_farm": {
        "name": "Newbie Farm",
        "levels": "1-5",
        "entry": "teleport newbie",
        "keywords": ["farm", "barn", "small path", "trail", "corn field"],
        "services": ["little spring", "potatoes"],
        "hazards": ["farmer hits hard for low levels"],
    },
    "sewers": {
        "name": "Midgaard Sewers",
        "levels": "4-8",
        "entry": "d from The Dump or Tournament Yard",
        "keywords": ["sewer", "pipe", "fissure", "under the pit", "the pit", "the shaft", "odd intersection", "narrow ledge", "narrow eastern ledge", "another intersection", "dark passageway", "dark hallway", "edge of the water"],
        "services": [],
        "hazards": ["DEATH TRAP: Mid-Air off The Broad Ledge (n)", "darkness (keep torch)", "aggressive sewer rats/spiders/maggots", "deep water & high MV drain"],
    },
    "haon_dor": {
        "name": "Haon Dor",
        "levels": "4-10",
        "entry": "w from Outside The West Gate Of Midgaard",
        "keywords": ["light forest", "shaded path", "forest clearing", "small cabin", "edge of the forest"],
        "services": [],
        "hazards": ["forest maze", "high MV drain"],
    },
    "hills_foothills": {
        "name": "Hills / Caves / Foothills",
        "levels": "5-10",
        "entry": "e from East Gate -> n from The Plains",
        "keywords": ["the plains", "the hills", "the cave", "the tunnel", "many tunnels", "smelly tunnel", "light cave", "the valley", "foothills", "shadow grove", "high tower", "copse of trees"],
        "services": [],
        "hazards": ["East Gate locks at night", "mountain lions", "closed gate at High Tower"],
    },
    "great_chain": {
        "name": "The Great Chain Of Naris",
        "levels": "5+",
        "entry": "u from The Road Crossing",
        "keywords": ["chain", "naris"],
        "services": [],
        "hazards": ["steep vertical chain", "high MV drain"],
    },
    "chessboard": {
        "name": "Chessboard",
        "levels": "12-20",
        "entry": "chessboard",
        "keywords": ["white square", "black square", "chessboard"],
        "services": [],
        "hazards": ["high-level aggressive pieces (Black Knight/Queen/King)"],
    },
}


class MemoryStore:
    """Persistent long-term map + learned facts stored as JSON."""

    def __init__(self, path: pathlib.Path, ttl_hours: float = 0.0):
        self.path = path
        self.ttl_seconds = max(0.0, ttl_hours) * 3600.0
        self.data = {
            "latest_score": "Not checked yet (run 'score' early to check level, XP, and gold).",
            "rooms": {},
            "notes": [],
            "mob_xp": {},
            "mob_consider": {},
            "mob_yield": {},
            "zones": [],
            "zone_cards": {},
            "snippets": {},
            "teleport_targets": {},
        }
        bak_path = path.with_name(path.name + ".bak")
        for candidate in (path, bak_path):
            if not candidate.exists():
                continue
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data.update({k: loaded[k] for k in self.data if k in loaded})
                    self.data["rooms"] = {
                        k: info for k, info in self.data["rooms"].items()
                        if isinstance(info, dict)
                        and (not info.get("exits") or self._key_has_exits_suffix(k))
                    }
                    self._normalize_and_prune()
                    break
            except (OSError, json.JSONDecodeError):
                continue
        if not isinstance(self.data.get("zone_cards"), dict):
            self.data["zone_cards"] = {}
        if not isinstance(self.data.get("snippets"), dict):
            self.data["snippets"] = {}
        for zid, card in DEFAULT_ZONE_CARDS.items():
            if zid not in self.data["zone_cards"] or not isinstance(self.data["zone_cards"][zid], dict):
                self.data["zone_cards"][zid] = dict(card)
                continue
            existing = self.data["zone_cards"][zid]
            kws = existing.setdefault("keywords", [])
            if isinstance(kws, list):
                for kw in card.get("keywords", []):
                    if kw not in kws:
                        kws.append(kw)

    @staticmethod
    def _key_has_exits_suffix(key: str) -> bool:
        """Return True for normal `... [e,w]` keys or collision-disambiguated `... [e,w] #hash` keys."""
        if key.endswith("]"):
            return True
        if " #" in key:
            return key.rsplit(" #", 1)[0].endswith("]")
        return False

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
        payload = json.dumps(self.data, indent=2) + "\n"
        tmp_path = self.path.with_name(self.path.name + ".tmp")
        bak_path = self.path.with_name(self.path.name + ".bak")
        tmp_path.write_text(payload, encoding="utf-8")
        if self.path.exists():
            try:
                shutil.copy2(self.path, bak_path)
            except OSError:
                pass
        os.replace(tmp_path, self.path)

    def ensure_room(self, room: str, exits: list[str] | None = None):
        rooms = self.data["rooms"]
        entry = rooms.setdefault(room, {"exits": [], "neighbors": {}, "failed": [], "updated_at": time.time()})
        entry["updated_at"] = time.time()
        if exits:
            for ex in exits:
                if ex not in entry["exits"]:
                    entry["exits"].append(ex)

    def resolve_room_key(
        self,
        base_key: str,
        fingerprint: str = "",
        exits: list[str] | None = None,
    ) -> str:
        """Return a stable room key, disambiguating same-label rooms by description."""
        rooms = self.data["rooms"]
        if base_key not in rooms:
            self.ensure_room(base_key, exits)
            if fingerprint:
                rooms[base_key]["fingerprint"] = fingerprint
            return base_key
        entry = rooms[base_key]
        stored = entry.get("fingerprint")
        if not fingerprint or not stored:
            if fingerprint and not stored:
                entry["fingerprint"] = fingerprint
            self.ensure_room(base_key, exits)
            return base_key
        if stored == fingerprint:
            self.ensure_room(base_key, exits)
            return base_key
        prefix = f"{base_key} #"
        for key, info in rooms.items():
            if key.startswith(prefix) and info.get("fingerprint") == fingerprint:
                self.ensure_room(key, exits)
                return key
        suffix = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:8]
        new_key = f"{base_key} #{suffix}"
        self.ensure_room(new_key, exits)
        rooms[new_key]["fingerprint"] = fingerprint
        return new_key

    @staticmethod
    def _failed_directions(info: dict) -> set[str]:
        dirs: set[str] = set()
        for item in info.get("failed", []):
            cmd = str(item).strip().lower()
            if cmd in DIR_ALIASES:
                dirs.add(DIR_ALIASES[cmd])
        return dirs

    def record_move(self, from_room: str | None, direction: str, to_room: str):
        if not from_room:
            return
        self.ensure_room(from_room)
        self.ensure_room(to_room)
        entry = self.data["rooms"][from_room]
        entry["neighbors"][direction] = to_room
        canon = DIR_ALIASES.get(direction.strip().lower())
        failed = entry.get("failed", [])
        entry["failed"] = [
            item for item in failed
            if DIR_ALIASES.get(str(item).strip().lower()) != canon
        ]
        if canon:
            meta = entry.setdefault("edge_meta", {}).setdefault(canon, {})
            meta.pop("locked", None)
            meta["last_verified"] = int(time.time())

    def record_edge_meta(
        self,
        room: str | None,
        direction: str,
        *,
        locked: bool | None = None,
        requires: str | None = None,
        obstacle: str | None = None,
        one_way: bool | None = None,
    ) -> None:
        """Store typed ontology metadata (locked, requires, obstacle, one_way, last_verified) for a directed exit."""
        if not room:
            return
        canon = DIR_ALIASES.get(direction.strip().lower())
        if not canon:
            return
        self.ensure_room(room)
        meta = self.data["rooms"][room].setdefault("edge_meta", {}).setdefault(canon, {})
        if locked is not None:
            if locked:
                meta["locked"] = True
            else:
                meta.pop("locked", None)
        if one_way is not None:
            if one_way:
                meta["one_way"] = True
            else:
                meta.pop("one_way", None)
        if requires:
            meta["requires"] = requires
        if obstacle:
            meta["obstacle"] = obstacle
        meta["last_verified"] = int(time.time())

    def record_zone_hazard(self, room_or_zone: str | None, hazard: str) -> None:
        """Append a hazard string to the matching zone card if not already present."""
        card = self.find_zone_card(room_or_zone)
        clean = hazard.strip()
        if not card or not clean:
            return
        hazards = card.setdefault("hazards", [])
        if not any(str(h).strip().lower() == clean.lower() for h in hazards):
            hazards.append(clean)

    def get_edge_meta(self, room: str | None, direction: str) -> dict:
        """Return stored metadata dict for (room, direction), or {} if none."""
        if not room or room not in self.data["rooms"]:
            return {}
        canon = DIR_ALIASES.get(direction.strip().lower())
        if not canon:
            return {}
        return dict(self.data["rooms"][room].get("edge_meta", {}).get(canon, {}))

    def record_failure(self, room: str | None, command: str):
        if not room:
            return
        self.ensure_room(room)
        failed = self.data["rooms"][room]["failed"]
        if command not in failed:
            failed.append(command)
            if len(failed) > 8:
                del failed[0]
        canon = DIR_ALIASES.get(command.strip().lower())
        if canon and canon in self.data["rooms"][room].get("edge_meta", {}):
            self.data["rooms"][room]["edge_meta"][canon]["last_verified"] = int(time.time())

    def clear_failed_moves(self, room: str | None):
        """Forget failed movement directions in `room` (e.g. a gate opened again)."""
        if not room or room not in self.data["rooms"]:
            return
        entry = self.data["rooms"][room]
        entry["failed"] = [
            item for item in entry.get("failed", [])
            if str(item).strip().lower() not in DIR_ALIASES
        ]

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
        "with a needle",
        "easy.",
        "fairly easy",
        "the perfect match",
    )
    UNSAFE_CONSIDER = (
        "need some luck",
        "need a lot of luck",
        "feel lucky, punk",
        "you are mad",
        "are you mad",
    )

    @staticmethod
    def _normalize_mob_key(target: str) -> str:
        clean = " ".join(target.strip().lower().split())
        if "." in clean and clean.split(".", 1)[0].isdigit():
            clean = clean.split(".", 1)[1]
        for article in ("a ", "an ", "the "):
            if clean.startswith(article):
                clean = clean[len(article):].strip()
                break
        return clean

    def record_consider(self, target: str, verdict_text: str, level: int = 1) -> bool | None:
        clean = self._normalize_mob_key(target)
        lower = verdict_text.lower()
        safe: bool | None = None
        if any(m in lower for m in self.SAFE_CONSIDER):
            safe = True
        elif any(m in lower for m in self.UNSAFE_CONSIDER):
            safe = False
        if clean and safe is not None:
            entry = self.data.setdefault("mob_consider", {}).setdefault(clean, {})
            entry.update({
                "verdict": verdict_text.splitlines()[0].strip()[:80],
                "safe": safe,
                "level": int(level),
            })
        return safe

    def record_mob_role(self, target: str, role: str, alignment: str = "unknown", summary: str = "") -> None:
        clean = self._normalize_mob_key(target)
        if not clean:
            return
        entry = self.data.setdefault("mob_consider", {}).setdefault(clean, {})
        entry["role"] = role
        entry["alignment"] = alignment
        if summary:
            entry["summary"] = summary[:120]

    def get_mob_role(self, target: str) -> str | None:
        mc = self.data.get("mob_consider", {})
        clean = self._normalize_mob_key(target)
        entry = mc.get(clean) or mc.get(target.strip().lower())
        if entry and entry.get("role"):
            return entry["role"]
        parts = clean.split()
        keyword = parts[-1] if parts else ""
        if not keyword:
            return None
        # Only inherit from a single-word entry (e.g. 'lumberjack' -> 'john the lumberjack'),
        # or for a single-word query when all matching entries agree on the same role.
        if len(parts) > 1:
            kw_entry = mc.get(keyword)
            if kw_entry and kw_entry.get("role"):
                return kw_entry["role"]
            return None
        roles = {
            candidate["role"]
            for key, candidate in mc.items()
            if candidate.get("role") and (kc := self._normalize_mob_key(key)) and kc.split()[-1] == keyword
        }
        return next(iter(roles)) if len(roles) == 1 else None

    def is_mob_safe(self, target: str, level: int = 1) -> bool | None:
        clean = " ".join(target.strip().lower().split())
        entry = self.data.get("mob_consider", {}).get(clean)
        if not entry or "safe" not in entry:
            return None
        if entry["safe"]:
            return True
        # Re-evaluate unsafe mobs after leveling up.
        if level > int(entry.get("level", 1)):
            return None
        return False

    def update_zones(self, zones: list[dict]):
        if not zones:
            return
        by_kw = {z["keyword"]: z for z in self.data.get("zones", []) if isinstance(z, dict) and "keyword" in z}
        for z in zones:
            by_kw[z["keyword"]] = z
        self.data["zones"] = sorted(by_kw.values(), key=lambda z: (z["min_level"], z["keyword"]))

    def recommend_zone(self, level: int) -> dict | None:
        matches = [
            z for z in self.data.get("zones", [])
            if int(z.get("min_level", 99)) <= level <= int(z.get("max_level", 0))
        ]
        return matches[0] if matches else None

    def record_mob_xp(self, mob: str, xp: int, room: str | None = None):
        clean = " ".join(mob.strip().lower().split())
        if not clean:
            return
        self.data.setdefault("mob_xp", {})[clean] = int(xp)
        y = self.data.setdefault("mob_yield", {}).setdefault(clean, {"kills": 0, "total_xp": 0, "total_gold": 0, "rooms": []})
        y["kills"] += 1
        y["total_xp"] += int(xp)
        if room and room not in y["rooms"]:
            y["rooms"].append(room)

    def record_loot_gold(self, mob: str, gold: int):
        clean = " ".join(mob.strip().lower().split())
        if not clean:
            return
        y = self.data.setdefault("mob_yield", {}).setdefault(clean, {"kills": 0, "total_xp": 0, "total_gold": 0, "rooms": []})
        y["total_gold"] += int(gold)

    def zero_xp_mobs(self) -> list[str]:
        return sorted(m for m, xp in self.data.get("mob_xp", {}).items() if xp <= 1)

    @staticmethod
    def _edge_meta_blocks(
        meta: dict,
        satisfied_reqs: set[str],
        now: float,
        lock_ttl_seconds: int,
    ) -> bool:
        """Return True if typed edge metadata currently blocks traversal."""
        requires = meta.get("requires")
        if meta.get("locked"):
            verified = meta.get("last_verified")
            expired = (
                isinstance(verified, (int, float))
                and lock_ttl_seconds > 0
                and (now - verified) >= lock_ttl_seconds
            )
            return not (expired or (requires and requires in satisfied_reqs))
        return bool(requires and requires not in satisfied_reqs)

    @staticmethod
    def _edge_meta_reopens(
        meta: dict,
        satisfied_reqs: set[str],
        now: float,
        lock_ttl_seconds: int,
    ) -> bool:
        """Return True if a previously failed edge is now stale/reopenable."""
        if not isinstance(meta, dict):
            return False
        verified = meta.get("last_verified")
        expired = (
            isinstance(verified, (int, float))
            and lock_ttl_seconds > 0
            and (now - verified) >= lock_ttl_seconds
        )
        requires = meta.get("requires")
        if meta.get("locked"):
            return expired or bool(requires and requires in satisfied_reqs)
        if requires:
            return requires in satisfied_reqs
        # Legacy/plain movement failures (e.g. closed gate recorded before typed
        # lock metadata) expire with the same TTL once their edge is old.
        return expired

    def effective_failed_commands(
        self,
        room: str | None,
        satisfied_reqs: set[str] | None = None,
        lock_ttl_seconds: int = 300,
    ) -> list[str]:
        """Return room failures excluding movement edges that can be retried again."""
        if not room or room not in self.data["rooms"]:
            return []
        info = self.data["rooms"][room]
        reqs = satisfied_reqs or set()
        now = time.time()
        edge_meta = info.get("edge_meta", {})
        result: list[str] = []
        for item in info.get("failed", []):
            cmd = str(item).strip().lower()
            direction = DIR_ALIASES.get(cmd)
            if not direction:
                parts = cmd.split()
                if len(parts) >= 2 and parts[0] in ("open", "unlock"):
                    direction = DIR_ALIASES.get(parts[-1])
            if direction:
                meta = edge_meta.get(direction)
                if isinstance(meta, dict) and self._edge_meta_reopens(meta, reqs, now, lock_ttl_seconds):
                    continue
            result.append(item)
        return result

    def _blocked_directions(
        self,
        info: dict,
        satisfied_reqs: set[str] | None = None,
        lock_ttl_seconds: int = 300,
    ) -> set[str]:
        """Return failed directions plus edges blocked by active locks or unmet `requires`."""
        reqs = satisfied_reqs or set()
        now = time.time()
        edge_meta = info.get("edge_meta", {})
        blocked = self._failed_directions(info)
        for d, meta in edge_meta.items():
            if not isinstance(meta, dict):
                continue
            if self._edge_meta_blocks(meta, reqs, now, lock_ttl_seconds):
                blocked.add(d)
            elif d in blocked and self._edge_meta_reopens(meta, reqs, now, lock_ttl_seconds):
                blocked.discard(d)
        return blocked

    def unexplored_exits(self, room: str | None, satisfied_reqs: set[str] | None = None) -> list[str]:
        """Return exits not yet mapped to neighbors and not marked failed or blocked."""
        if not room or room not in self.data["rooms"]:
            return []
        info = self.data["rooms"][room]
        blocked = self._blocked_directions(info, satisfied_reqs)
        return [
            e for e in info["exits"]
            if e not in info["neighbors"] and e not in blocked
        ]

    def next_step_to_unexplored(self, start_room: str, satisfied_reqs: set[str] | None = None) -> tuple[str, str] | None:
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
            if room != start_room and self.unexplored_exits(room, satisfied_reqs=satisfied_reqs):
                return first_dir or "", room
            blocked = self._blocked_directions(info, satisfied_reqs)
            for d, dst in sorted(info["neighbors"].items()):
                if d in blocked:
                    continue
                if dst not in visited and dst in rooms:
                    visited.add(dst)
                    queue.append((dst, first_dir or d))
        return None

    @staticmethod
    def _room_title(room: str) -> str:
        return room.split(" | ", 1)[0].split(" [", 1)[0].strip().lower()

    def record_teleport(self, keyword: str, dest_room: str | None) -> None:
        """Record a virtual `teleport <keyword>` (or `recall` for midgaard) destination room."""
        kw = keyword.strip().lower()
        if not kw or not dest_room:
            return
        self.ensure_room(dest_room)
        self.data.setdefault("teleport_targets", {})[kw] = dest_room

    def get_teleport_targets(self) -> dict[str, str]:
        """Return mapping of teleport keyword -> destination room key."""
        return dict(self.data.get("teleport_targets", {}))

    def _bfs_path(
        self,
        start_room: str,
        needle: str,
        satisfied_reqs: set[str] | None = None,
        *,
        allow_teleport: bool = False,
    ) -> tuple[str, list[str]] | None:
        rooms = self.data["rooms"]
        teleport_targets = self.data.get("teleport_targets", {}) if allow_teleport else {}
        for exact in (True, False):
            def _match(r: str) -> bool:
                title = self._room_title(r)
                if exact:
                    return r.lower() == needle or title == needle or title.removeprefix("the ") == needle
                return needle in title

            if _match(start_room):
                return start_room, []
            visited = {start_room}
            queue: collections.deque[tuple[str, list[str]]] = collections.deque([(start_room, [])])
            if allow_teleport and teleport_targets:
                for kw, dst in sorted(teleport_targets.items()):
                    if dst in visited or dst not in rooms:
                        continue
                    cmd = "recall" if kw == "midgaard" else f"teleport {kw}"
                    if _match(dst):
                        return dst, [cmd]
                    visited.add(dst)
                    queue.append((dst, [cmd]))
            while queue:
                room, path = queue.popleft()
                info = rooms.get(room)
                if not info:
                    continue
                blocked = self._blocked_directions(info, satisfied_reqs)
                for d, dst in sorted(info["neighbors"].items()):
                    if d in blocked or dst in visited or dst not in rooms:
                        continue
                    next_path = path + [d]
                    if _match(dst):
                        return dst, next_path
                    visited.add(dst)
                    queue.append((dst, next_path))
        return None

    def find_path(
        self,
        start_room: str,
        target_query: str,
        satisfied_reqs: set[str] | None = None,
    ) -> tuple[str, list[str]] | None:
        """BFS over mapped neighbors (plus virtual `teleport` edges when `teleporter` is carried)."""
        rooms = self.data["rooms"]
        needle = target_query.strip().lower()
        if not needle or start_room not in rooms:
            return None

        walk_res = self._bfs_path(start_room, needle, satisfied_reqs=satisfied_reqs, allow_teleport=False)
        reqs = satisfied_reqs or set()
        if "teleporter" not in reqs or not self.data.get("teleport_targets"):
            return walk_res
        if walk_res is not None and len(walk_res[1]) <= 3:
            return walk_res
        tele_res = self._bfs_path(start_room, needle, satisfied_reqs=satisfied_reqs, allow_teleport=True)
        if tele_res is None:
            return walk_res
        if walk_res is None or len(tele_res[1]) < len(walk_res[1]):
            return tele_res
        return walk_res

    def format_pinned_context(self, current_room: str | None, level: int = 1) -> str:
        lines = [
            f"Discovered rooms: {len(self.data['rooms'])}",
            f"Latest Score Snapshot:\n{self.data['latest_score']}",
        ]
        if current_room and current_room in self.data["rooms"]:
            info = self.data["rooms"][current_room]
            exits = info["exits"]
            neighbors = info["neighbors"]
            unexplored = self.unexplored_exits(current_room)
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
        if (yields := self.data.get("mob_yield")):
            top = sorted(
                ((m, v["total_xp"] // max(1, v["kills"]), v["total_gold"] // max(1, v["kills"])) for m, v in yields.items() if v.get("kills", 0) > 0),
                key=lambda item: item[1],
                reverse=True,
            )[:3]
            if top:
                lines.append("Top Yield Mobs: " + ", ".join(f"{m} (~{xp}xp/{g}g)" for m, xp, g in top))
        if (zone := self.recommend_zone(level)) is not None:
            lines.append(f"Recommended Zone (L{level}): {zone['area']} (teleport {zone['keyword']}, {zone['min_level']}-{zone['max_level']})")
        if (card := self.find_zone_card(current_room)) is not None:
            lines.append(self.format_zone_card(card))
        if (deaths := self.data.get("deaths")):
            lines.append("Recent Deaths:")
            for d in deaths[-3:]:
                lines.append(f"- {d.get('ts', '?')} at {d.get('room', '?')} (cmd={d.get('cmd', '?')!r}): {d.get('killer_hint', '')}")
        if self.data["notes"]:
            lines.append("Learned Notes:")
            for n in self.data["notes"][-6:]:
                text = n["text"] if isinstance(n, dict) else str(n)
                lines.append(f"- {text}")
        return "\n".join(lines)

    def upsert_zone_card(self, zone_id: str, **fields) -> dict:
        cards = self.data.setdefault("zone_cards", {})
        entry = dict(cards.get(zone_id, {"name": zone_id, "levels": "?", "entry": "", "keywords": [zone_id], "services": [], "hazards": []}))
        entry.update(fields)
        entry["updated_at"] = time.time()
        cards[zone_id] = entry
        self.save()
        return entry

    def find_zone_card(self, room_or_zone: str | None) -> dict | None:
        if not room_or_zone:
            return None
        low = room_or_zone.lower()
        cards = self.data.get("zone_cards", {})
        if low in cards:
            return cards[low]
        title = low.split(" | ", 1)[0]
        # Prefer more specific zones (non-midgaard) before broad midgaard keywords.
        ordered = sorted(cards.items(), key=lambda kv: (kv[0] == "midgaard", kv[0]))
        for _zid, card in ordered:
            if card.get("name", "").lower() in title:
                return card
            if any(kw.lower() in title for kw in card.get("keywords", [])):
                return card
        return None

    @staticmethod
    def format_zone_card(card: dict) -> str:
        parts = [f"Zone: {card.get('name', '?')} ({card.get('levels', '?')})"]
        if card.get("entry"):
            parts.append(f"Entry: {card['entry']}")
        if card.get("services"):
            parts.append("Services: " + ", ".join(card["services"]))
        if card.get("hazards"):
            parts.append("Hazards: " + "; ".join(card["hazards"]))
        return " | ".join(parts)

    def record_snippet(self, key: str | None, text: str, max_per_key: int = 5) -> None:
        if not key:
            return
        cleaned = " ".join(text.split()).strip()
        if not cleaned:
            return
        if len(cleaned) > 180:
            cleaned = cleaned[:177] + "..."
        bucket = self.data.setdefault("snippets", {}).setdefault(key, [])
        if cleaned not in bucket:
            bucket.append(cleaned)
            if len(bucket) > max_per_key:
                del bucket[:-max_per_key]

    def get_snippets(self, room: str | None = None, text: str = "", limit: int = 2) -> list[str]:
        snippets = self.data.get("snippets", {})
        if not isinstance(snippets, dict) or limit <= 0:
            return []
        hits: list[str] = []
        if room and room in snippets:
            for item in reversed(snippets[room]):
                if item not in hits:
                    hits.append(item)
                if len(hits) >= limit:
                    return hits
        low = text.lower()
        if low:
            for key, items in snippets.items():
                if key == room or len(key) < 3:
                    continue
                if key.lower() in low:
                    for item in reversed(items):
                        if item not in hits:
                            hits.append(item)
                        if len(hits) >= limit:
                            return hits
        return hits
