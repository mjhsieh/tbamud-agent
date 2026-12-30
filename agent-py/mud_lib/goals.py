"""Deterministic natural-language goal parser for MudSession and mud_agent."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

from mud_lib.skills import load_world_config

_DEFAULT_GOAL_ALIASES: dict[str, str] = {
    "newbie zone": "The Plains",
    "newbie": "The Plains",
    "haon dor": "Haon-Dor",
    "haon-dor": "Haon-Dor",
    "sewer": "The Grand Sewer",
    "sewers": "The Grand Sewer",
}

_MODE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("bank", ("deposit", "withdraw", "atm", "bank")),
    ("recover", ("drink", "eat", "thirst", "hunger", "rest", "sleep", "heal", "recover")),
    ("shop", ("buy", "sell", "shop", "vendor", "armory", "weapon shop", "magic shop", "general store")),
    ("gear", ("gear", "gears", "equip", "equipment", "armor", "weapon", "upgrade")),
    ("hunt", ("hunt", "kill", "fight", "xp", "level", "grind", "farm")),
    ("explore", ("explore", "map", "scout", "wander", "visit")),
)


@dataclass(frozen=True)
class GoalSpec:
    """Structured representation of a natural-language player goal."""

    raw: str
    mode: str = "unknown"
    target_zone: str | None = None
    target_room: str | None = None
    target_item: str | None = None


def _match_zone(low: str, memory: Any, aliases: dict[str, str]) -> str | None:
    # Prefer longest alias match first so "newbie zone" beats "newbie".
    for alias, zone in sorted(aliases.items(), key=lambda kv: -len(kv[0])):
        if re.search(rf"\b{re.escape(alias.lower())}\b", low):
            return zone
    cards = memory.data.get("zone_cards", {}) if memory and hasattr(memory, "data") else {}
    ordered = sorted(cards.items(), key=lambda kv: (kv[0] == "midgaard", -len(str(kv[1].get("name", "")))))
    for zid, card in ordered:
        if not isinstance(card, dict):
            continue
        name = str(card.get("name", "")).strip()
        if name and name.lower() in low:
            return name
        if zid and zid.lower() in low:
            return name or zid
        for kw in card.get("keywords", []):
            if kw and str(kw).lower() in low:
                return name or str(kw)
    return None


def _match_room(low: str, memory: Any) -> str | None:
    rooms = memory.data.get("rooms", {}) if memory and hasattr(memory, "data") else {}
    best_room: str | None = None
    best_len = 0
    for room_key in rooms:
        title = str(room_key).split(" | ", 1)[0].strip().lower()
        if len(title) < 4:
            continue
        if title in low and len(title) > best_len:
            best_room = room_key
            best_len = len(title)
    return best_room


def _extract_item(low: str) -> str | None:
    m = re.search(r"\b(?:buy|sell|get|find)\s+(?:a|an|the\s+)?([a-z][a-z\s-]{1,30})$", low)
    if not m:
        return None
    item = re.sub(r"^(?:a|an|the)\s+", "", m.group(1).strip())
    return item or None


def parse_goal(
    goal: str | None,
    memory: Any = None,
    world_config: dict[str, Any] | None = None,
) -> GoalSpec:
    """Parse a natural-language goal string into a structured GoalSpec."""
    raw = (goal or "").strip()
    if not raw:
        return GoalSpec(raw="", mode="unknown")
    low = raw.lower()
    cfg = world_config if world_config is not None else load_world_config()
    aliases = dict(_DEFAULT_GOAL_ALIASES)
    for k, v in (cfg.get("goal_aliases") or {}).items():
        aliases[str(k).lower()] = str(v)

    target_zone = _match_zone(low, memory, aliases)
    target_room = _match_room(low, memory)
    target_item = _extract_item(low)

    mode = "unknown"
    for candidate_mode, keywords in _MODE_KEYWORDS:
        if any(re.search(rf"\b{re.escape(kw)}\b", low) for kw in keywords):
            mode = candidate_mode
            break
    if mode == "unknown" and (target_room or target_zone):
        mode = "goto"

    return GoalSpec(
        raw=raw,
        mode=mode,
        target_zone=target_zone,
        target_room=target_room,
        target_item=target_item,
    )


def resolve_goal_targets(spec: GoalSpec, session: Any, limit: int = 3) -> list[str]:
    """Return up to `limit` reachable room titles matching `spec` via MemoryStore.find_path()."""
    memory = getattr(session, "memory", None)
    current_room = getattr(session, "current_room", None)
    if not memory or not current_room or spec.mode == "unknown":
        return []
    reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
    candidates: list[str] = []
    if spec.target_room:
        candidates.append(spec.target_room)
    if spec.target_zone and hasattr(memory, "find_zone_card"):
        zone_low = spec.target_zone.lower()
        for room_key in memory.data.get("rooms", {}):
            card = memory.find_zone_card(room_key)
            if card and str(card.get("name", "")).strip().lower() == zone_low:
                candidates.append(room_key)
                if len(candidates) >= 8:
                    break
        if not candidates:
            candidates.append(spec.target_zone)
    if spec.mode in ("shop", "gear"):
        item_low = (spec.target_item or "").lower()
        if any(w in item_low for w in ("sword", "dagger", "mace", "axe", "club", "weapon")):
            candidates.extend(["The Weapon Shop", "The Armory", "The General Store"])
        else:
            candidates.extend(["The Armory", "The Weapon Shop", "The General Store"])
    elif spec.mode == "bank":
        candidates.extend(["The Temple Of Midgaard", "The Reception"])
    elif spec.mode == "recover":
        candidates.extend(["The Temple Square", "The Bakery"])

    cur_title = current_room.split(" | ", 1)[0].strip().lower()
    seen: set[str] = set()
    reachable: list[str] = []
    for cand in candidates:
        title = str(cand).split(" | ", 1)[0].strip()
        tlow = title.lower()
        if not title or tlow in seen or tlow == cur_title:
            continue
        if memory.find_path(current_room, cand, satisfied_reqs=reqs) is not None:
            seen.add(tlow)
            reachable.append(title)
            if len(reachable) >= limit:
                break
    return reachable


def format_goal_spec(spec: GoalSpec, session: Any = None) -> str | None:
    """Format a compact GOAL_SPEC line for prompts when `spec` is actionable."""
    if spec.mode == "unknown":
        return None
    parts = [f"mode={spec.mode}"]
    if spec.target_zone:
        parts.append(f"zone={spec.target_zone}")
    if spec.target_room:
        parts.append(f"room={spec.target_room.split(' | ', 1)[0].strip()}")
    if spec.target_item:
        parts.append(f"item={spec.target_item}")
    if session is not None:
        parts.append(f"gold={int(getattr(session, 'gold', 0) or 0)}g")
        targets = resolve_goal_targets(spec, session)
        if targets:
            parts.append("goto_options=" + ", ".join(targets))
    return "GOAL_SPEC: " + " | ".join(parts)

