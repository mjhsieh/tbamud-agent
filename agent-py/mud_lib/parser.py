"""tbaMUD text parsers for rooms, exits, combat state, and score stats."""

from __future__ import annotations

import hashlib
import re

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

COMBAT_MARKERS = (
    "fighting for your life",
    "fighting you!",
    "hits you",
    "pierces you",
    "crushes you",
    "slashes you",
    "massacres you",
    "obliterates you",
    "annihilates you",
    "panic! you couldn't escape",
    "tickles you",
    "strikes you",
    "misses you",
    "tries to hit you",
    "you lunge at",
    "you barely",
    "you pierce ",
    "you slash ",
    "you stab ",
    "you crush ",
    "you pound ",
    "you hit the ",
    "you hit a ",
    "you miss ",
    "you miss your kick",
    "full-circle kick",
    "you try to pierce",
    "you try to slash",
    "you try to hit",
    "stabs at you",
    "claws at you",
    "missed you",
    "desperate slash",
    "your slash at",
    "your pierce at",
    "your kick",
    "is incapacitated",
    "is mortally wounded",
    "massacres you",
    "obliterates you",
    "annihilates you",
    "that really did hurt",
    "stop bleeding",
)


def parse_room_details(text: str) -> tuple[str | None, list[str], str]:
    """Extract (room_key, exits, description_fingerprint) from a room block."""
    match = EXITS_RE.search(text)
    if not match:
        return None, [], ""

    exits = [
        e.strip("() \t").lower()
        for e in match.group(1).split()
        if e.strip("() \t").lower() in DIR_ALIASES
    ]
    before = text[:match.start()].splitlines()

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
        return None, exits, ""

    block.reverse()
    title = block[0].strip()
    desc_idx = 1
    for idx, line in enumerate(block):
        if not line.startswith("   ") and idx + 1 < len(block) and block[idx + 1].startswith("   "):
            title = line.strip()
            desc_idx = idx + 1
            break

    desc_line = " ".join(block[desc_idx].split())[:36] if desc_idx < len(block) else ""
    desc_full = " ".join(" ".join(line.split()) for line in block[desc_idx:]).strip().lower()
    fingerprint = hashlib.sha1(desc_full.encode("utf-8")).hexdigest()[:16] if desc_full else ""
    label = f"{title} | {desc_line}" if desc_line else title
    key = f"{label} [{','.join(sorted(exits))}]" if exits else label
    return key, exits, fingerprint


def parse_room(text: str) -> tuple[str | None, list[str]]:
    """Extract (room_key, exits) from a tbaMUD room block if present."""
    key, exits, _ = parse_room_details(text)
    return key, exits


def is_in_combat(text: str) -> bool:
    """Return True if server output indicates active combat."""
    lower = text.lower()
    if re.search(r"dead!\s+r\.i\.p\.", lower) and "fighting you!" not in lower and "fighting for your life" not in lower:
        return False
    return any(m in lower for m in COMBAT_MARKERS)


def parse_score_stats(text: str) -> dict:
    """Extract hp, max_hp, xp, gold, and level from tbaMUD score/prompt output."""
    stats = {}
    hp_m = re.search(r"You have (\d+)\((\d+)\) hit", text)
    if hp_m:
        stats["hp"] = int(hp_m.group(1))
        stats["max_hp"] = int(hp_m.group(2))
    mv_m = re.search(r"and (\d+)\((\d+)\) movement points", text)
    if mv_m:
        stats["mv"] = int(mv_m.group(1))
        stats["max_mv"] = int(mv_m.group(2))
    prompt_m = re.search(r"(\d+)H\s+\d+M\s+(\d+)V\b", text)
    if prompt_m:
        stats.setdefault("hp", int(prompt_m.group(1)))
        stats.setdefault("mv", int(prompt_m.group(2)))
    xp_m = re.search(r"You have (\d+) exp,\s*(\d+) gold coins", text)
    if xp_m:
        stats["xp"] = int(xp_m.group(1))
        stats["gold"] = int(xp_m.group(2))
    lvl_m = re.search(r"\(level (\d+)\)", text)
    if lvl_m:
        stats["level"] = int(lvl_m.group(1))
    return stats


def parse_zones(text: str) -> list[dict]:
    """Extract capitalized teleportable zones and level ranges from `help zones` output."""
    zones = []
    for line in text.splitlines():
        m = re.match(r"^\s*\d+\s+(.+?)\s+--\s+.+?\s+(\d+)\s*-\s*(\d+)\s*$", line)
        if not m:
            continue
        area = m.group(1).strip()
        min_lvl, max_lvl = int(m.group(2)), int(m.group(3))
        caps = re.findall(r"[A-Z]{3,}", area)
        if caps:
            zones.append({
                "area": area,
                "keyword": caps[0].lower(),
                "min_level": min_lvl,
                "max_level": max_lvl,
            })
    return zones


def parse_inventory_items(text: str) -> list[str]:
    """Extract clean item names from tbaMUD `inventory` output."""
    m = re.search(r"You are carrying:\s*\n(.*)", text, re.DOTALL | re.IGNORECASE)
    if not m:
        return []
    items: list[str] = []
    for raw in m.group(1).splitlines():
        line = raw.strip()
        if not line or line.lower() == "nothing." or re.match(r"^\d+H\s+\d+M\s+\d+V\b", line):
            continue
        line = re.sub(r"^\(\s*\d+\)\s*", "", line)
        line = re.sub(r"\s*\.\..*$", "", line).strip()
        if line:
            items.append(line)
    return items


def parse_equipment_items(text: str) -> list[str]:
    """Extract equipped slot lines from tbaMUD `equipment` output."""
    m = re.search(r"You are using:\s*\n(.*)", text, re.DOTALL | re.IGNORECASE)
    if not m:
        return []
    items: list[str] = []
    for raw in m.group(1).splitlines():
        line = raw.strip()
        if not line or line.lower() == "nothing." or re.match(r"^\d+H\s+\d+M\s+\d+V\b", line):
            continue
        items.append(line)
    return items


def parse_equipment_slots(eq_items: list[str]) -> dict[str, dict[str, str]]:
    """Parse `equipment` lines into `{slot_name: {item, kw, raw}}`."""
    slots: dict[str, dict[str, str]] = {}
    for line in eq_items:
        m = re.match(r"^<([^>]+)>\s+(.+)$", line.strip())
        if not m:
            continue
        slot = m.group(1).strip().lower()
        raw_item = re.sub(r"\s*\((?:lit|glowing|humming|invisible)\)\s*", " ", m.group(2), flags=re.IGNORECASE)
        clean_item = re.sub(r"\s*\.\..*$", "", raw_item).strip()
        words = re.findall(r"[a-z]+", clean_item.lower())
        kw = words[-1] if words else ""
        slots[slot] = {"item": clean_item, "kw": kw, "raw": line}
    return slots


def parse_value_output(text: str) -> int | None:
    """Extract coin offer from shopkeeper `value <item>` output."""
    m = re.search(
        r"(?:i(?:'ll| will) give you|worth)\s+(\d+)\s+(?:gold\s+)?coins?",
        text,
        re.IGNORECASE,
    )
    return int(m.group(1)) if m else None


def parse_identify_output(text: str) -> dict | None:
    """Parse shopkeeper `identify <item>` or `recite <scroll> <item>` output."""
    if "Type:" not in text:
        return None
    if not any(
        marker in text
        for marker in ("Cost to Sell:", "Object '", "Weight:", "AC-apply:", "Can be worn on:", "average per-round damage")
    ):
        return None
    info: dict = {}
    if (name_m := re.search(r"^(?:Name:\s*|Object\s+')([^'\n]+)", text, re.MULTILINE)):
        info["name"] = name_m.group(1).strip()
    if (type_m := re.search(r"^Type:\s*(\S+)", text, re.MULTILINE)):
        info["type"] = type_m.group(1).strip().upper()
    if (wear_m := re.search(r"^Can be worn on:\s*(.+)$", text, re.MULTILINE)):
        info["wear"] = wear_m.group(1).strip().upper()
    if (cost_m := re.search(r"^Cost to Sell:\s*(\d+)", text, re.MULTILINE)):
        info["cost_to_sell"] = int(cost_m.group(1))
    if (dmg_m := re.search(r"average per-round damage of (\d+(?:\.\d+)?)", text, re.IGNORECASE)):
        info["avg_dmg"] = float(dmg_m.group(1))
    if (ac_m := re.search(r"AC-apply:\s*\[(-?\d+)\]", text, re.IGNORECASE)):
        info["ac_apply"] = int(ac_m.group(1))
    return info


_ROOM_ITEM_MARKERS = (
    "was left here",
    "grows nearby",
    "on the ground here",
    "has been dropped here",
    "is lying here",
    "lies here",
    'labeled "teleporter"',
)


def parse_room_items(text: str) -> list[str]:
    """Extract ground item / corpse lines following `[ Exits: ... ]` in room output."""
    match = EXITS_RE.search(text)
    if not match:
        return []
    items: list[str] = []
    for raw in text[match.end():].splitlines():
        line = raw.strip()
        if not line or re.match(r"^\d+H\s+\d+M\s+\d+V\b", line):
            continue
        low = line.lower()
        if any(m in low for m in _ROOM_ITEM_MARKERS):
            items.append(line)
    return items


_ROOM_CLUE_RE = re.compile(
    r"\b(signpost|sign(?!\s+of\b)|plaque|notice(?!\s+(?:that|you|him|her|it|the|a|an)\b)|poster|inscription)\b"
    r"|(?:^|\b(?:a|an|the|small|crumpled|parchment|paper|written)\s+)(note)\b",
    re.IGNORECASE,
)


def parse_room_clues(text: str) -> list[str]:
    """Extract readable static clue keywords (sign, plaque, notice, etc.) from room output."""
    if not EXITS_RE.search(text):
        return []
    clues: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or re.match(r"^\d+H\s+\d+M\s+\d+V\b", line):
            continue
        low = line.lower()
        if "corpse" in low:
            continue
        for m in _ROOM_CLUE_RE.finditer(low):
            kw = m.group(1) or m.group(2)
            if kw and kw not in clues:
                clues.append(kw)
    return clues


def truncate(text: str, max_chars: int = 450) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "\n...(truncated)"
