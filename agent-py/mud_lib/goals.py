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
