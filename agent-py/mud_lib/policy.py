"""Decision policy, HINT generation, and prompt builder for tbaMUD agents."""

from __future__ import annotations

import re

from mud_lib.llm import sanitize_for_apfel
from mud_lib.parser import DIR_ALIASES, REVERSE_DIR, is_in_combat, parse_score_stats, truncate

DEFAULT_PERSONALITY = "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse')."
_GUARD_KEYWORDS = ("cityguard", "peacekeeper")
_SEVERE_DMG_MARKERS = (
    "massacres you",
    "obliterates you",
    "annihilates you",
    "that really did hurt",
    "stop bleeding",
)
_PROTECTED_NPCS = (
    "weaponsmith", "armorer", "baker", "shopkeeper", "waiter",
    "maid", "guildmaster", "receptionist", "bartender", "soul",
)
PROTECTED_ITEMS = ("teleporter", "canteen", "danish", "potato", "torch", "lantern")


def is_protected_item(name: str) -> bool:
    low = name.lower()
    return any(tok in low for tok in PROTECTED_ITEMS)


def can_afford_purchase(gold: int, price: int, reserve: int = 30) -> tuple[bool, str]:
    """Enforce food gold reserve and >50% spend confirmation rule for vendor buys."""
    if price < 0:
        return False, "invalid price"
    if gold - price < reserve:
        return False, f"keeps < {reserve}g reserve ({gold}g - {price}g)"
    if price > gold * 0.5:
        return False, f"confirm >50% gold spend ({price}g / {gold}g)"
    return True, "ok"


def extract_hint_command(hint: str | None) -> str | None:
    if not hint:
        return None
    m = re.search(r"use '([^']+)'", hint, re.IGNORECASE)
    return m.group(1) if m else None


_LEADING_ANSI_SEQ_RE = re.compile(r"^\s*((?:\x1b\[[0-9;]+m)+)")
_ANSI_MOB_CODES = {"33", "93"}    # yellow (tbaMUD CCYEL, act.informative.c:408)
_ANSI_OBJ_CODES = {"32", "92"}    # green  (tbaMUD CCGRN, act.informative.c:103,211)
_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def classify_entity_line_ansi(raw_line: str) -> str | None:
    """Classify a room entity line via its leading ANSI SGR color code ('mob', 'object', or None)."""
    m = _LEADING_ANSI_SEQ_RE.match(raw_line)
    if not m:
        return None
    last_cls: str | None = None
    for sgr in re.findall(r"\x1b\[([0-9;]+)m", m.group(1)):
        codes = set(sgr.split(";"))
        if codes & _ANSI_MOB_CODES:
            last_cls = "mob"
        elif codes & _ANSI_OBJ_CODES:
            last_cls = "object"
        elif codes == {"0"}:
            last_cls = None
    return last_cls


def unknown_npc_keyword(session) -> str | None:
    """Extract a target keyword for the first un-considered NPC line in session.last_output."""
    raw_source = getattr(session, "last_raw_output", "") or ""
    use_raw = bool(raw_source) and bool(re.search(r"\[\s*Exits:[^\]]*\]", _ANSI_STRIP_RE.sub("", raw_source)))
    source = raw_source if use_raw else session.last_output
    m = re.search(r"\[\s*Exits:[^\]]*\]", source)
    if not m:
        return None
    skip_words = (
        "corpse", "fountain", "board", "teleporter", "teller machine",
        "sign", "note", "chest", "lying here", "dropped here",
        "left here", "growing here", "babbles here", "pile of",
        "pool of", "puddle", "boulder", "rock", "stone", "statue",
        "altar", "well", "pond", "barrel", "crate", "table", "chair",
        "bench", "plaque", "pedestal", "corn", "potato", "mushroom",
        "flower", "tree", "bush", "portal", "lever", "button",
    )
    mob_verbs = r"\s+(?:is here|stands here|sits here|is scuttling|is sneaking|is wandering|is roaming|is sniffing|is looking|is waiting)\b"
    considered = session.memory.data.get("mob_consider", {}) if session.memory else {}
    for raw_line in source[m.end():].splitlines():
        ansi_cls = classify_entity_line_ansi(raw_line) if use_raw else None
        if ansi_cls == "object":
            continue
        s = _ANSI_STRIP_RE.sub("", raw_line).strip()
        low = s.lower()
        if not s or re.match(r"^\d+H\s+\d+M\s+\d+V\b", s):
            continue
        if ansi_cls != "mob":
            if any(w in low for w in skip_words) or not re.search(mob_verbs, low):
                continue
        elif "corpse" in low:
            continue
        low = re.sub(r"^(?:there\s+(?:is|are)|here\s+(?:stands?|sits?|lies?|is))\s+(?:a|an|the)\s+", "", low)
        subj = re.split(
            r"\s+(?:here\b|is|are|has|have|wants?|stands?|sits?|lies?|watches?|looks?|patrols?|wanders?|waits?|walks?|runs?|flies?|floats?|roams?|springs?|laughs?|offers?|greets?|ignores?|rushes?|washes?|draws?|smiles?|stares?|waves?|peers?|attacks?|charges?|leaps?|jumps?|prowls?|lurks?|crouches?|blocks?|hovers?|bobs?|sings?|yells?|shouts?|screams?|growls?|snarls?|hisses?|sleeps?|rests?|circles?|paces?|crawls?|slithers?|creeps?|stomps?|lumbers?|stalks?|oozes?|swims?|glides?|scuttles?)\b",
            low,
            maxsplit=1,
        )[0]
        words = [
            w for w in re.findall(r"[a-z]{3,}", subj)
            if w not in {"you", "him", "her", "them", "his", "its", "your", "yourself", "here", "there", "and", "the", "for", "with", "from", "into", "that", "who", "which"}
        ]
        if not words:
            continue
        kw = words[-1]
        if f"consider {kw}" in session.memory.data.get("rooms", {}).get(session.current_room or "", {}).get("failed", []):
            continue
        if kw not in considered:
            return kw
    return None


def prioritized_hint(
    session,
    unexplored: list[str],
    path_hint: tuple[str, str] | None,
    stats: dict,
    failed: list[str],
) -> str | None:
    """Return a single highest-priority HINT line for apfel."""
    lower = session.last_output.lower()
    in_combat = is_in_combat(session.last_output)
    hp = stats.get("hp")
    max_hp = stats.get("max_hp") or getattr(session, "max_hp", None)
    low_hp_flee = 8 if not max_hp else max(8, int(max_hp * 0.4))
    if in_combat and hp is not None and hp <= low_hp_flee:
        return "HP critical! Use 'flee'"
    if in_combat and any(g in lower for g in _GUARD_KEYWORDS):
        return "Guard aggro! Use 'flee'"
    if in_combat and any(m in lower for m in _SEVERE_DMG_MARKERS):
        return "Severe damage! Use 'flee'"
    if in_combat and session.memory:
        exits_m = re.search(r"\[\s*exits:[^\]]*\]", lower)
        combat_text = lower[exits_m.end():] if exits_m else lower
        combat_live = "\n".join(l for l in combat_text.splitlines() if "corpse of" not in l)
        for mob_key in sorted(session.memory.data.get("mob_consider", {})):
            clean_key = re.sub(r"^(?:a|an|the)\s+", "", mob_key).strip()
            if not clean_key:
                continue
            if session.memory.is_mob_safe(mob_key, level=session.level) is False and re.search(rf"\b{re.escape(clean_key)}\b", combat_live):
                return f"Unsafe target ({clean_key})! Use 'flee'"
    if in_combat:
        if not getattr(session, "has_kick", True) or session.last_command.lower() == "kick":
            return "Combat round -> use 'wait'"
        return "In combat -> use 'kick' or 'wait'"
    if "think about the stars" in lower or "you're stunned" in lower or "you are stunned!" in lower:
        return "Stunned (0 HP) -> use 'wait'"
    if session.position != "standing" and (session.hungry or session.thirsty) and not session._recovery_blocked():
        return "Needs while resting -> use 'wake'" if session.position == "sleeping" else "Needs while resting -> use 'stand'"
    if session.position != "standing" and not stats:
        return "Check recovery -> use 'score'"
    if session.position != "standing":
        max_hp = stats.get("max_hp") or session.max_hp
        max_mv = stats.get("max_mv") or session.max_mv
        hp_val = stats.get("hp")
        mv_val = stats.get("mv")
        still_low_hp = hp_val is not None and max_hp is not None and hp_val < int(max_hp * 0.7)
        still_low_mv = mv_val is not None and max_mv is not None and mv_val < int(max_mv * 0.5)
        if session._needs_rest(stats) or still_low_hp or still_low_mv:
            return "Resting -> use 'wait'"
    if session.position == "sleeping" and not session._needs_rest(stats):
        return "Recovered -> use 'wake'"
    if session.position != "standing" and not session._needs_rest(stats):
        return "Recovered -> use 'stand'"
    if session.light_out and (
        "it is pitch black" in lower
        or "alas, you cannot go that way" in lower
        or any(m in lower for m in ("don't seem to have a torch", "do not have a torch", "already using a light"))
    ):
        if int(getattr(session, "_dark_backouts", 0)) >= 3 or "alas, you cannot go that way" in lower:
            return "Dark & stuck -> use 'recall'"
        if any(m in lower for m in ("don't seem to have a torch", "do not have a torch", "already using a light")):
            move_dir = getattr(session, "last_move_dir", "") or DIR_ALIASES.get(session.last_command.lower(), "")
            rev = REVERSE_DIR.get(move_dir)
            if rev:
                return f"Dark & no torch -> back out via '{rev}'"
            return "No torch in bag -> use 'recall'"
        return "Pitch black -> use 'hold torch'"
    if getattr(session, "need_light_swap", False) and "it is pitch black" not in lower:
        if session.last_command.lower() == "remove torch":
            return "Light burned out -> use 'hold torch'"
        return "Light burned out -> use 'remove torch'"
    if getattr(session, "need_light_buy", False) and "it is pitch black" not in lower:
        if session.memory and session._has_mapped_room("general store") and getattr(session, "gold", 0) >= 15:
            return "Out of light -> use 'recover'"
    if 'labeled "teleporter"' in lower:
        return "Useful item -> use 'get teleporter'"
    if "r.i.p." in lower:
        return "Loot corpse -> use 'get all corpse'"
    if "the corpse of" in lower and "seems to be empty" in lower:
        return "Clean up empty corpse -> use 'sac corpse'"
    if getattr(session, "practice_pending", False) and "guildmaster" in lower:
        return "Leveled up! -> use 'practice'"
    gold = int(getattr(session, "gold", 0) or stats.get("gold", 0) or 0)
    bank_gold = int(getattr(session, "bank_gold", 0) or 0)
    has_long_sword = bool(getattr(session, "has_long_sword", False))
    if "automatic teller machine" in lower and not in_combat:
        if not has_long_sword and bank_gold > 0 and gold < 821 and (gold + bank_gold) >= 821 and not getattr(session, "_upgrade_withdraw_active", False):
            need_amt = 821 - gold
            return f"Upgrade ready ({gold + bank_gold}g) -> use 'withdraw {need_amt}'"
        if gold >= 200 and not getattr(session, "_upgrade_withdraw_active", False):
            return f"Bank excess gold -> use 'deposit {gold - 100}'"
    if "weaponsmith" in lower and not in_combat and not has_long_sword:
        if gold >= 821 and "buy long sword" not in failed:
            return "Upgrade weapon -> use 'buy long sword'"
    if getattr(session, "bag_full", False) and not in_combat:
        at_shop = any(v in lower for v in ("weaponsmith", "armorer", "shopkeeper"))
        bag_items = getattr(session, "bag_items", [])
        if not bag_items and session.last_command.lower() != "inventory":
            return "Bag full at shop -> use 'inventory'" if at_shop else "Bag full -> use 'inventory'"
        for item_name in bag_items:
            if is_protected_item(item_name):
                continue
            words = re.findall(r"[a-z]+", item_name.lower())
            if not words:
                continue
            kw = words[-1]
            if at_shop and f"sell {kw}" not in failed:
                return f"Bag full at shop -> use 'sell {kw}'"
            if f"junk {kw}" not in failed:
                return f"Bag full -> use 'junk {kw}'"
        if session.last_command.lower() != "inventory":
            return "Bag full at shop -> use 'inventory'" if at_shop else "Bag full -> use 'inventory'"
    if (rec := session._recovery_hint()) is not None:
        if "eat danish" in failed and session.hungry and not session.thirsty:
            return "No food in bag -> use 'recover'"
        return rec
    if session._needs_rest(stats):
        return "Low HP/stamina -> use 'recover'"
    last_dir = DIR_ALIASES.get(session.last_command.lower())
    if (door_m := re.search(r"the ([a-z-]+) seems to be closed\.", lower)) and last_dir:
        return f"Door closed -> use 'open {door_m.group(1)} {last_dir}'"
    if session.memory and hasattr(session.memory, "find_zone_card"):
        if (zcard := session.memory.find_zone_card(session.current_room)) is not None:
            lvl_m = re.match(r"^\s*(\d+)", str(zcard.get("levels", "")))
            if lvl_m and int(lvl_m.group(1)) > int(getattr(session, "level", 1)) + 2:
                move_dir = getattr(session, "last_move_dir", "") or DIR_ALIASES.get(session.last_command.lower(), "")
                rev = REVERSE_DIR.get(move_dir)
                zname = zcard.get("name", "?")
                zlvls = zcard.get("levels", "?")
                if rev and rev not in failed:
                    return f"Zone {zname} ({zlvls}) too high for L{session.level} -> back out via '{rev}'"
                return f"Zone {zname} ({zlvls}) too high for L{session.level} -> use 'recall'"
    exits_m = re.search(r"\[\s*exits:[^\]]*\]", lower)
    search_text = lower[exits_m.end():] if exits_m else lower
    live_lower = "\n".join(l for l in search_text.splitlines() if "corpse of" not in l)
    guard_present = any(g in live_lower for g in _GUARD_KEYWORDS)
    protected_present = guard_present or any(p in live_lower for p in _PROTECTED_NPCS)
    if getattr(session, "_just_considered_safe", None) and not protected_present:
        safe_kw = re.sub(r"^(?:a|an|the)\s+", "", session._just_considered_safe).strip().split()[-1]
        role = session.memory.get_mob_role(session._just_considered_safe) if session.memory else None
        if role not in ("peaceful", "vendor", "guard"):
            if role is None and safe_kw not in getattr(session, "_looked_npcs", ()) and f"look {safe_kw}" not in failed:
                return f"Inspect NPC -> use 'look {safe_kw}'"
            return f"Safe XP target -> use 'kill {safe_kw}'"
    skip = set(session.memory.zero_xp_mobs()) if session.memory else set()
    if session.memory and not guard_present:
        for mob_key in sorted(session.memory.data.get("mob_consider", {})):
            clean_key = re.sub(r"^(?:a|an|the)\s+", "", mob_key).strip()
            if not clean_key or any(p in clean_key or clean_key in p for p in _PROTECTED_NPCS):
                continue
            role = session.memory.get_mob_role(mob_key)
            if role in ("peaceful", "vendor", "guard"):
                continue
            if re.search(rf"\b{re.escape(clean_key)}\b", live_lower) and not any(clean_key in s or s in clean_key for s in skip):
                target_kw = clean_key.split()[-1]
                safety = session.memory.is_mob_safe(mob_key, level=session.level)
                if safety is True:
                    if role is None and target_kw not in getattr(session, "_looked_npcs", ()) and f"look {target_kw}" not in failed:
                        return f"Inspect NPC -> use 'look {target_kw}'"
                    return f"Safe XP target -> use 'kill {target_kw}'"
                if safety is None:
                    return f"Re-check target -> use 'consider {target_kw}'"
    if "kill him!" in lower and not any("newbie monster" in s for s in skip):
        return "Hostile cue -> use 'kill monster'"
    if not protected_present and (npc_kw := unknown_npc_keyword(session)) is not None:
        if not any(npc_kw in s or s in npc_kw for s in skip):
            return f"Unknown NPC -> use 'consider {npc_kw}'"
    room_snips = session.memory.data.get("snippets", {}).get(session.current_room or "", []) if session.memory else []
    already_read_sign = any(str(s).lower().startswith("read sign") for s in room_snips)
    if not already_read_sign and re.search(r"\bsign\b", lower) and re.search(r"\bread\b", lower):
        return "Unread sign -> use 'read sign'"
    if unexplored:
        return f"Explore exit -> use '{unexplored[0]}'"
    if path_hint:
        return f"Follow path -> use '{path_hint[0]}'"
    return None


_LAST_ERROR_MARKERS = (
    "Alas, you cannot go that way",
    "You do not see that here",
    "They aren't here",
    "You don't seem to have",
    "It seems to be locked",
    "You need a boat to go there",
    "In your dreams, or what?",
    "Drink from what?",
    "That player is not here.",
    "Entrance is Prohibited!",
    "Huh?!",
)


def _extract_last_error(text: str) -> str | None:
    for line in text.splitlines():
        s = line.strip()
        if any(marker in s for marker in _LAST_ERROR_MARKERS):
            return s
    return None


def build_apfel_prompt(
    session,
    goal: str,
    recent: list[str],
    personality: str = "",
    sanitize: bool = True,
) -> str:
    """Build the compact tactical prompt sent to apfel (or frontier models when sanitize=False)."""
    assert session.memory is not None
    room_info = session.memory.data["rooms"].get(session.current_room or "", {})
    exits = room_info.get("exits", [])
    neighbors = room_info.get("neighbors", {})
    unexplored = session.memory.unexplored_exits(session.current_room)
    failed = room_info.get("failed", [])
    hint = session.memory.next_step_to_unexplored(session.current_room or "")
    stats = parse_score_stats(session.last_output)
    hp_str = f"{stats['hp']}H" if "hp" in stats else "unknown"
    in_combat = "yes" if is_in_combat(session.last_output) else "no"
    eff_personality = personality or session.personality
    if eff_personality == DEFAULT_PERSONALITY and not session.thirsty and not session.hungry:
        eff_personality = "Needs=none (do NOT drink/eat/recover unless Needs shows thirsty/hungry). Focus on GOAL."
    lines = [
        f"PERSONALITY: {eff_personality}",
        f"GOAL: {goal}",
        f"STATE: Room={session.current_room or 'Unknown'} | HP={hp_str} | IN_COMBAT={in_combat} | Needs={session._needs_label()} | Food={session.food_status} | Unexplored={','.join(unexplored) or 'none'}",
    ]
    if exits:
        exits_desc = ", ".join(f"{d}->{neighbors[d]}" if d in neighbors else f"{d}->?" for d in exits)
        lines.append(f"EXITS: {exits_desc}")
    if hasattr(session.memory, "find_zone_card") and (zcard := session.memory.find_zone_card(session.current_room)) is not None:
        hazards = "; ".join(zcard.get("hazards", []))
        zline = f"ZONE: {zcard.get('name', '?')} ({zcard.get('levels', '?')})"
        if hazards:
            zline += f" | Hazards: {hazards}"
        lines.append(zline)
    if hasattr(session.memory, "get_snippets"):
        snips = session.memory.get_snippets(session.current_room, session.last_output, limit=2)
        if snips:
            lines.append("FACTS: " + " ; ".join(snips))
    if (session.thirsty or session.hungry) and session._recovery_blocked():
        lines.append("NEEDS_NOTE: Food/water not in bag and Bakery/fountain not mapped yet; explore to find them.")
    if (single_hint := prioritized_hint(session, unexplored, hint, stats, failed)) is not None:
        lines.append(f"HINT: {single_hint}")
    if (skip := session.memory.zero_xp_mobs()):
        lines.append(f"SKIP_MOBS (0 XP): {', '.join(skip)}")
    if failed:
        lines.append(f"AVOID: {', '.join(failed)}")
    if (last_err := _extract_last_error(session.last_output)) is not None:
        lines.append(f"LAST_ERROR: {last_err} (do not retry blindly)")
    clean = sanitize_for_apfel if sanitize else (lambda s: s)
    if recent:
        lines.append("RECENT: " + " ; ".join(clean(r) for r in recent[-2:]))
    lines.append(f"SERVER:\n{clean(truncate(session.last_output, 450))}")
    return "\n".join(lines)
