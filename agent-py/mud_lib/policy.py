"""Decision policy, HINT generation, and prompt builder for tbaMUD agents."""

from __future__ import annotations

import re

from mud_lib.llm import sanitize_for_apfel
from mud_lib.parser import DIR_ALIASES, REVERSE_DIR, is_in_combat, parse_score_stats, truncate
from mud_lib.skills import DEFAULT_SKILLS, PROTECTED_ITEMS, SkillContext, is_protected_item, load_world_config

DEFAULT_PERSONALITY = "Follow HINT; otherwise explore safe rooms, consider/fight safe mobs for XP, and collect coins."
LEGACY_DEFAULT_PERSONALITIES = frozenset({
    "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse').",
})
_NEEDS_NONE_OVERRIDE = "Needs=none (do NOT drink/eat/recover). Focus on GOAL."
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
# NPCs that are friendly only inside a specific zone (e.g. mercenaries in
# Midgaard's thieves' alley) but may be valid kill targets elsewhere.
_WORLD_CFG = load_world_config()
_ZONE_PROTECTED_NPCS = {
    str(k).lower(): tuple(str(v).lower() for v in vals)
    for k, vals in _WORLD_CFG.get("zone_protected_npcs", {"midgaard": ["mercenary"]}).items()
}
_HUNT_TARGETS = tuple(_WORLD_CFG.get("hunt_targets", ("The Edge Of The Forest", "The Plains", "The Grand Sewer")))


def _current_zone_name(session) -> str:
    memory = getattr(session, "memory", None)
    room = getattr(session, "current_room", None)
    if not memory or not room or not hasattr(memory, "find_zone_card"):
        return ""
    card = memory.find_zone_card(room)
    if not card:
        return ""
    return str(card.get("name", "")).strip().lower()


def is_zone_scoped_protected(name: str) -> bool:
    """Return True for NPC keywords protected only in certain zones."""
    low = name.strip().lower()
    return any(
        any(tok in low for tok in tokens)
        for tokens in _ZONE_PROTECTED_NPCS.values()
    )


def is_protected_npc(name: str, session=None) -> bool:
    """Return True if a target is protected/friendly in the current context."""
    low = name.strip().lower()
    if any(tok in low for tok in _PROTECTED_NPCS):
        return True
    if not is_zone_scoped_protected(low):
        return False
    if session is None:
        return True
    zone = _current_zone_name(session)
    if not zone:
        return False
    return any(tok in low for tok in _ZONE_PROTECTED_NPCS.get(zone, ()))


def effective_mob_role(session, target: str) -> str | None:
    """Return stored role, ignoring zone-scoped friendly roles outside their zone."""
    role = session.memory.get_mob_role(target) if getattr(session, "memory", None) else None
    if (
        role in ("peaceful", "vendor", "guard")
        and is_zone_scoped_protected(target)
        and not is_protected_npc(target, session)
    ):
        return None
    return role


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


def requires_teleporter(command: str) -> bool:
    """Return True for commands handled by the carried teleporter object trigger."""
    c = command.strip().lower()
    return c == "recall" or c == "teleport" or c.startswith("teleport ")


def guard_teleporter_command(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Return a replacement command if `command` needs a teleporter the session lacks."""
    if getattr(session, "has_teleporter", False) or not requires_teleporter(command):
        return None
    if fallback_hint_cmd and not requires_teleporter(fallback_hint_cmd):
        return fallback_hint_cmd
    return "look"


def translate_llm_command(command: str) -> str | None:
    """Translate natural-language verbs from the LLM into real tbaMUD commands."""
    c = command.strip()
    if not c:
        return None
    words = c.lower().split()
    if words[0] != "talk":
        return None
    rest = words[1:]
    while rest and rest[0] in ("to", "with", "at"):
        rest = rest[1:]
    translated = "look" if not rest else f"look {' '.join(rest)}"
    return translated if translated != c.lower() else None


_BARE_ARG_REQUIRED_COMMANDS = frozenset({"eat", "drink", "fill", "taste"})
_UNSUPPORTED_COMMAND_PREFIXES = frozenset({"search", "attack", "clean", "leave"})
_PLACEHOLDER_TARGETS = frozenset({"something", "nothing", "someone", "anyone"})
_GET_ALL_CONTAINERS = frozenset({
    "corpse", "bag", "chest", "sack", "pack", "pouch", "box", "crate", "barrel", "trunk", "container", "backpack",
})


def _is_invalid_command(command: str, session=None) -> bool:
    c = command.strip().lower()
    if not c:
        return True
    words = c.split()
    return (
        "?" in c
        or "->" in c
        or (len(words) == 1 and words[0] in _BARE_ARG_REQUIRED_COMMANDS)
        or words[0] in _UNSUPPORTED_COMMAND_PREFIXES
        or (len(words) >= 2 and words[0] in ("kill", "consider") and words[1] in _PLACEHOLDER_TARGETS)
        or (len(words) >= 2 and words[0] == "kill" and is_protected_npc(" ".join(words[1:]), session))
        or (len(words) >= 3 and words[0] == "look" and words[1] not in ("in", "at", "on"))
        or (len(words) >= 3 and words[0] == "get" and words[1] == "all" and words[2] not in _GET_ALL_CONTAINERS)
        or (len(words) >= 3 and words[0] == "get" and words[1] in ("gold", "coin", "coins") and words[2] in ("gold", "coin", "coins"))
        or (words[0] == "kick" and session is not None and not is_in_combat(getattr(session, "last_output", "")) and "dead! r.i.p." in getattr(session, "last_output", "").lower())
    )


def guard_redundant_look(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Block repeated `look <npc>` when that NPC was already inspected and a hint move exists."""
    words = command.strip().lower().split()
    if len(words) != 2 or words[0] != "look":
        return None
    target = words[1]
    looked = getattr(session, "_looked_npcs", ())
    last_cmd = getattr(session, "last_command", "").strip().lower()
    if target not in looked and last_cmd != f"look {target}":
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and fallback.lower() != f"look {target}":
        return fallback
    return None


def guard_invalid_command(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Return a replacement for malformed/unsupported LLM commands (bare eat/drink, search)."""
    if not _is_invalid_command(command, session):
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and not _is_invalid_command(fallback, session):
        return fallback
    return "look"


_CONSUMPTION_VERBS = {
    "thirst": frozenset({"drink", "fill"}),
    "hunger": frozenset({"eat", "taste"}),
}


def _is_unneeded_consumption(session, command: str) -> bool:
    words = command.strip().lower().split()
    if not words:
        return False
    verb = words[0]
    if verb in _CONSUMPTION_VERBS["thirst"]:
        return not getattr(session, "thirsty", False)
    if verb in _CONSUMPTION_VERBS["hunger"]:
        return not getattr(session, "hungry", False)
    return False


def guard_invalid_move(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Replace a bare move that is not a known exit of the current room."""
    words = command.strip().lower().split()
    if len(words) != 1:
        return None
    direction = DIR_ALIASES.get(words[0])
    if not direction:
        return None
    memory = getattr(session, "memory", None)
    room = getattr(session, "current_room", None)
    if not memory or not room or getattr(session, "light_out", False):
        return None
    info = memory.data.get("rooms", {}).get(room)
    if not info:
        return None
    exits = [
        DIR_ALIASES.get(str(e).strip().lower(), str(e).strip().lower())
        for e in info.get("exits", [])
    ]
    exits = [e for e in exits if e in DIR_ALIASES.values()]
    if not exits or direction in exits:
        return None
    fallback_words = (fallback_hint_cmd or "").strip().lower().split()
    if len(fallback_words) == 1:
        fb_dir = DIR_ALIASES.get(fallback_words[0])
        if fb_dir in exits:
            return fallback_hint_cmd
    reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
    failed_items = (
        memory.effective_failed_commands(room, satisfied_reqs=reqs)
        if hasattr(memory, "effective_failed_commands")
        else info.get("failed", [])
    )
    failed_dirs = {
        DIR_ALIASES.get(str(f).strip().lower(), str(f).strip().lower())
        for f in failed_items
    }
    candidates = [e for e in exits if e not in failed_dirs] or exits
    last_dir = getattr(session, "last_move_dir", "")
    rev = REVERSE_DIR.get(last_dir)
    preferred = [e for e in candidates if e != rev] or candidates
    return preferred[0]


def guard_unneeded_consumption(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Block eat/drink/fill/taste when the matching need is not active."""
    if not _is_unneeded_consumption(session, command):
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and not _is_unneeded_consumption(session, fallback):
        return fallback
    return "look"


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
    mob_verbs = r"\s+(?:is here|stands here|standing here|sits here|sitting here|is scuttling|is sneaking|is wandering|is roaming|is sniffing|is looking|is waiting|does\b)"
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
            r"\s+(?:here\b|is|are|has|have|does|do|wants?|stands?|standing|sits?|sitting|lies?|lying|watches?|watching|looks?|looking|patrols?|patrolling|wanders?|wandering|waits?|waiting|walks?|runs?|flies?|floats?|roams?|springs?|laughs?|offers?|greets?|ignores?|rushes?|washes?|draws?|smiles?|stares?|waves?|peers?|attacks?|charges?|leaps?|jumps?|prowls?|lurks?|crouches?|blocks?|hovers?|bobs?|sings?|yells?|shouts?|screams?|growls?|snarls?|hisses?|sleeps?|rests?|circles?|paces?|crawls?|slithers?|creeps?|stomps?|lumbers?|stalks?|oozes?|swims?|glides?|scuttles?|dashes?|scampers?|forages?|darts?|hops?|flutters?|grazes?)\b",
            low,
            maxsplit=1,
        )[0]
        subj = re.split(r"\s+(?:with|in|on|at|near|by|under|wearing|carrying|holding)\b", subj, maxsplit=1)[0]
        words = [
            w for w in re.findall(r"[a-z]{3,}", subj)
            if w not in {"you", "see", "him", "her", "them", "his", "its", "your", "yourself", "here", "there", "and", "the", "for", "with", "from", "into", "that", "who", "which", "standing", "sitting", "lying", "waiting"}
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
    if in_combat and "panic! you couldn't escape" in lower:
        return "Flee failed! Retry 'flee'"
    if in_combat and hp is not None and hp <= low_hp_flee:
        return "HP critical! Use 'flee'"
    prev_hp = getattr(session, "_prev_hp", None)
    if in_combat and hp is not None and prev_hp is not None and max_hp:
        hp_drop = prev_hp - hp
        if hp_drop >= max(20, int(max_hp * 0.30)):
            return f"Severe hit (-{hp_drop} HP)! Use 'flee'"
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
    if session.position != "standing":
        if not stats:
            return "Check recovery -> use 'score'"
        mv_val = stats.get("mv")
        if (
            (session.hungry or session.thirsty)
            and not session._recovery_blocked()
            and not session._needs_rest(stats)
            and (mv_val is None or mv_val > 10)
        ):
            return "Needs while resting -> use 'wake'" if session.position == "sleeping" else "Needs while resting -> use 'stand'"
        max_hp = stats.get("max_hp") or session.max_hp
        max_mv = stats.get("max_mv") or session.max_mv
        hp_val = stats.get("hp")
        still_low_hp = hp_val is not None and max_hp is not None and hp_val < int(max_hp * 0.7)
        mv_resume = max(20, int(max_mv * 0.25)) if max_mv is not None else 20
        still_low_mv = mv_val is not None and mv_val < mv_resume
        if session._needs_rest(stats) or still_low_hp or still_low_mv:
            return "Resting -> use 'wait'"
    if session.position == "sleeping" and not session._needs_rest(stats):
        return "Recovered -> use 'wake'"
    if session.position != "standing" and not session._needs_rest(stats):
        return "Recovered -> use 'stand'"
    skill_ctx = SkillContext(lower=lower, in_combat=in_combat, stats=stats, failed=failed)
    if (skill_hint := DEFAULT_SKILLS.first_hint(session, skill_ctx)) is not None:
        return skill_hint
    last_dir = DIR_ALIASES.get(session.last_command.lower())
    if (door_m := re.search(r"the ([a-z-]+) seems to be closed\.", lower)) and last_dir:
        open_cmd = f"open {door_m.group(1)} {last_dir}"
        if open_cmd not in failed:
            return f"Door closed -> use '{open_cmd}'"
    too_high_label: str | None = None
    if "this zone is above your recommended level" in lower:
        too_high_label = "Current zone"
    elif session.memory and hasattr(session.memory, "find_zone_card"):
        if (zcard := session.memory.find_zone_card(session.current_room)) is not None:
            lvl_m = re.match(r"^\s*(\d+)", str(zcard.get("levels", "")))
            if lvl_m and int(lvl_m.group(1)) > int(getattr(session, "level", 1)) + 2:
                too_high_label = f"Zone {zcard.get('name', '?')} ({zcard.get('levels', '?')})"
    if too_high_label is not None:
        move_dir = getattr(session, "last_move_dir", "") or DIR_ALIASES.get(session.last_command.lower(), "")
        rev = REVERSE_DIR.get(move_dir)
        if getattr(session, "has_teleporter", False):
            return f"{too_high_label} too high for L{session.level} -> use 'recall'"
        if session.memory:
            reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
            for safe_target in ("The Temple Square", "The Temple Of Midgaard"):
                if f"goto {safe_target}" not in failed and session.memory.find_path(session.current_room or "", safe_target, satisfied_reqs=reqs) is not None:
                    return f"{too_high_label} too high for L{session.level} -> use 'goto {safe_target}'"
        if rev and rev not in failed:
            return f"{too_high_label} too high for L{session.level} -> back out via '{rev}'"
        if session.memory:
            room_exits = session.memory.data.get("rooms", {}).get(session.current_room or "", {}).get("exits", [])
            for exit_dir in room_exits:
                if exit_dir not in failed:
                    return f"{too_high_label} too high for L{session.level} -> leave via '{exit_dir}'"
    exits_m = re.search(r"\[\s*exits:[^\]]*\]", lower)
    search_text = lower[exits_m.end():] if exits_m else lower
    live_lower = "\n".join(l for l in search_text.splitlines() if "corpse of" not in l)
    guard_present = any(g in live_lower for g in _GUARD_KEYWORDS)
    active_protected = list(_PROTECTED_NPCS)
    active_protected.extend(_ZONE_PROTECTED_NPCS.get(_current_zone_name(session), ()))
    protected_present = guard_present or any(p in live_lower for p in active_protected)
    if getattr(session, "_just_considered_safe", None) and not protected_present:
        safe_kw = re.sub(r"^(?:a|an|the)\s+", "", session._just_considered_safe).strip().split()[-1]
        role = effective_mob_role(session, session._just_considered_safe)
        if role not in ("peaceful", "vendor", "guard"):
            if role is None and safe_kw not in getattr(session, "_looked_npcs", ()) and f"look {safe_kw}" not in failed:
                return f"Inspect NPC -> use 'look {safe_kw}'"
            return f"Safe XP target -> use 'kill {safe_kw}'"
    skip = set(session.memory.zero_xp_mobs()) if session.memory else set()
    if session.memory and not guard_present:
        for mob_key in sorted(session.memory.data.get("mob_consider", {})):
            clean_key = re.sub(r"^(?:a|an|the)\s+", "", mob_key).strip()
            if not clean_key or is_protected_npc(clean_key, session):
                continue
            role = effective_mob_role(session, mob_key)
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
    clues = list(getattr(session, "room_clues", []) or [])
    if re.search(r"\bsign\b", lower) and re.search(r"\bread\b", lower) and "sign" not in clues:
        clues.append("sign")
    for clue_kw in clues:
        read_cmd = f"read {clue_kw}"
        already_read = any(str(s).lower().startswith(read_cmd) for s in room_snips)
        if not already_read and read_cmd not in failed:
            return f"Unread {clue_kw} -> use '{read_cmd}'"
    if unexplored:
        return f"Explore exit -> use '{unexplored[0]}'"
    if session.memory and hasattr(session, "_satisfied_edge_reqs") and "key" in session._satisfied_edge_reqs():
        edge_meta = session.memory.data["rooms"].get(session.current_room or "", {}).get("edge_meta", {})
        for d, meta in sorted(edge_meta.items()):
            if isinstance(meta, dict) and meta.get("locked") and meta.get("obstacle"):
                unlock_cmd = f"unlock {meta['obstacle']} {d}"
                if unlock_cmd not in failed:
                    return f"Key unlocks {meta['obstacle']} -> use '{unlock_cmd}'"
    if path_hint:
        return f"Follow path -> use '{path_hint[0]}'"
    if (
        not session.thirsty
        and not session.hungry
        and not session._needs_rest(stats)
        and session.memory
        and hasattr(session.memory, "find_zone_card")
    ):
        zcard = session.memory.find_zone_card(session.current_room)
        if zcard and str(zcard.get("name", "")).lower() == "midgaard":
            hunt_targets = _HUNT_TARGETS
            reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
            for target in hunt_targets:
                cmd = f"goto {target}"
                if cmd in failed or session.last_command.lower() == cmd.lower():
                    continue
                if session.memory.find_path(session.current_room or "", target, satisfied_reqs=reqs) is not None:
                    return f"Town mapped, leave to hunt -> use '{cmd}'"
        elif (session.current_room or "").startswith("A Road Through The Plains"):
            exits = session.memory.data["rooms"].get(session.current_room or "", {}).get("exits", [])
            if "w" in exits and "w" not in failed:
                return "Continue west toward Haon-Dor -> use 'w'"
    if session.memory:
        room_info = session.memory.data.get("rooms", {}).get(session.current_room or "", {})
        neighbors = room_info.get("neighbors", {})
        exits = [
            DIR_ALIASES.get(str(e).strip().lower(), str(e).strip().lower())
            for e in room_info.get("exits", [])
        ]
        failed_dirs = {
            DIR_ALIASES.get(str(f).strip().lower(), str(f).strip().lower())
            for f in failed
        }
        reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
        blocked = (
            session.memory._blocked_directions(room_info, reqs)
            if hasattr(session.memory, "_blocked_directions")
            else failed_dirs
        )
        candidates = [e for e in exits if e in neighbors and e not in failed_dirs and e not in blocked]
        if candidates:
            last_dir = getattr(session, "last_move_dir", "")
            rev = REVERSE_DIR.get(last_dir)
            recent = getattr(session, "recent_rooms", []) or []
            last_seen = {r: idx for idx, r in enumerate(recent)}
            counts = getattr(session, "room_visit_counts", {}) or {}

            def _exit_rank(d: str) -> tuple[int, int, int]:
                dst = neighbors.get(d, "")
                return (counts.get(dst, 0), last_seen.get(dst, -1), 1 if d == rev else 0)

            best = min(candidates, key=_exit_rank)
            return f"Leave room -> use '{best}'"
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


_STATIC_SYNTAX_EXAMPLES = (
    "corpse -> get all corpse",
    "empty corpse -> sac corpse",
    "shop -> identify <kw>",
    "safe mob -> kill <kw>",
)


def _render_ontology_lessons(session, room_info: dict, reqs: set[str], clean) -> str | None:
    """Render compact blocked-exit reasons and room death causes from existing ontology data."""
    parts: list[str] = []
    edge_meta = room_info.get("edge_meta", {}) if isinstance(room_info, dict) else {}
    for d, meta in sorted(edge_meta.items()):
        if not isinstance(meta, dict):
            continue
        req = meta.get("requires")
        if meta.get("locked") and (not req or req not in reqs):
            obs = meta.get("obstacle") or "door"
            parts.append(f"{d} {obs} locked (needs {req or 'key'})")
        elif req and req not in reqs:
            parts.append(f"{d} needs {req}")
        if len(parts) >= 2:
            break
    cur_title = (session.current_room or "").split(" | ", 1)[0].split(" [", 1)[0].strip().lower()
    deaths = session.memory.data.get("deaths", []) if session.memory else []
    for d_ev in reversed(deaths[-5:]):
        if not isinstance(d_ev, dict):
            continue
        d_room = str(d_ev.get("room", "")).split(" | ", 1)[0].split(" [", 1)[0].strip().lower()
        if cur_title and d_room == cur_title:
            kh = clean(str(d_ev.get("killer_hint", "")).strip())
            parts.append(f"prior death here ({kh[:55]})" if kh else "prior death here")
            break
    return "; ".join(parts) if parts else None


def build_apfel_prompt(
    session,
    goal: str,
    recent: list[str],
    personality: str = "",
    sanitize: bool = True,
    use_examples: bool = False,
    fewshot_index=None,
    rich_context: bool = False,
) -> str:
    """Build the compact tactical prompt sent to apfel (or frontier models when sanitize=False)."""
    assert session.memory is not None
    room_info = session.memory.data["rooms"].get(session.current_room or "", {})
    exits = room_info.get("exits", [])
    neighbors = room_info.get("neighbors", {})
    reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
    unexplored = session.memory.unexplored_exits(session.current_room, satisfied_reqs=reqs)
    failed = (
        session.memory.effective_failed_commands(session.current_room or "", satisfied_reqs=reqs)
        if hasattr(session.memory, "effective_failed_commands")
        else room_info.get("failed", [])
    )
    hint = session.memory.next_step_to_unexplored(session.current_room or "", satisfied_reqs=reqs)
    stats = parse_score_stats(session.last_output)
    hp_str = f"{stats['hp']}H" if "hp" in stats else "unknown"
    in_combat = "yes" if is_in_combat(session.last_output) else "no"
    raw_personality = (personality or session.personality or "").strip()
    is_default_personality = (
        not raw_personality
        or raw_personality == DEFAULT_PERSONALITY
        or raw_personality in LEGACY_DEFAULT_PERSONALITIES
    )
    eff_personality = DEFAULT_PERSONALITY if is_default_personality else raw_personality
    eff_goal = goal
    if not session.thirsty and not session.hungry:
        eff_goal = re.sub(r"\bsolve\s+thirst\s*>\s*hunger[,;\s]*", "", eff_goal, flags=re.IGNORECASE).strip() or goal
        if is_default_personality:
            eff_personality = _NEEDS_NONE_OVERRIDE
        else:
            eff_personality = f"{eff_personality} | {_NEEDS_NONE_OVERRIDE}"
    clean = sanitize_for_apfel if sanitize else (lambda s: s)
    has_teleporter = bool(getattr(session, "has_teleporter", False))
    lines = [
        f"PERSONALITY: {eff_personality}",
        f"GOAL: {eff_goal}",
        f"STATE: Room={clean(session.current_room or 'Unknown')} | HP={hp_str} | IN_COMBAT={in_combat} | Needs={session._needs_label()} | Food={session.food_status} | Teleporter={'yes' if has_teleporter else 'no'} | Unexplored={','.join(unexplored) or 'none'}",
    ]
    if not has_teleporter:
        lines.append("NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.")
    if exits:
        exits_desc = ", ".join(f"{d}->{neighbors[d]}" if d in neighbors else f"{d}->?" for d in exits)
        lines.append(f"EXITS: {exits_desc}")
    if hasattr(session.memory, "find_zone_card") and (zcard := session.memory.find_zone_card(session.current_room)) is not None:
        hazards = "; ".join(zcard.get("hazards", []))
        zline = f"ZONE: {zcard.get('name', '?')} ({zcard.get('levels', '?')})"
        if hazards:
            zline += f" | Hazards: {hazards}"
        lines.append(zline)
    if rich_context:
        eq_items = getattr(session, "eq_items", []) or []
        bag_items = getattr(session, "bag_items", []) or []
        if eq_items:
            lines.append("EQ: " + "; ".join(clean(str(x)) for x in eq_items[:6]))
        if bag_items:
            lines.append("BAG: " + ", ".join(clean(str(x)) for x in bag_items[:8]))
    if hasattr(session.memory, "get_snippets"):
        snips = session.memory.get_snippets(session.current_room, session.last_output, limit=4 if rich_context else 2)
        if snips:
            lines.append("FACTS: " + " ; ".join(snips))
    if (session.thirsty or session.hungry) and session._recovery_blocked():
        lines.append("NEEDS_NOTE: Food/water not in bag and Bakery/fountain not mapped yet; explore to find them.")
    if (single_hint := prioritized_hint(session, unexplored, hint, stats, failed)) is not None:
        lines.append(f"HINT: {clean(single_hint)}")
    if (skip := session.memory.zero_xp_mobs()):
        lines.append(f"SKIP_MOBS (0 XP): {', '.join(skip)}")
    if failed:
        lines.append(f"AVOID: {', '.join(failed)}")
    if (lessons_line := _render_ontology_lessons(session, room_info, reqs, clean)) is not None:
        lines.append(f"LESSONS: {lessons_line}")
    if use_examples:
        dyn = (
            fewshot_index.retrieve(
                session.current_room,
                prioritized_hint(session, unexplored, hint, stats, failed),
                in_combat == "yes",
                session.last_output,
                limit=4 if rich_context else 2,
            )
            if fewshot_index is not None
            else []
        )
        ex_list = dyn if dyn else _STATIC_SYNTAX_EXAMPLES
        lines.append("EXAMPLES: " + " | ".join(clean(ex) for ex in ex_list))
    if not re.search(r"\[\s*Exits:[^\]]*\]", session.last_output, re.IGNORECASE):
        last_room = getattr(session, "last_room_output", "") or ""
        if last_room.strip() and last_room.strip() != session.last_output.strip():
            lines.append(f"ROOM_CONTEXT (unchanged):\n{clean(truncate(last_room, 600 if rich_context else 350))}")
    if (last_err := _extract_last_error(session.last_output)) is not None:
        lines.append(f"LAST_ERROR: {last_err} (do not retry blindly)")
    if recent:
        lines.append("RECENT: " + " ; ".join(clean(r) for r in recent[-(5 if rich_context else 2):]))
    lines.append(f"SERVER:\n{clean(truncate(session.last_output, 800 if rich_context else 450))}")
    return "\n".join(lines)


def resolve_guardrail_command(
    session: Any,
    hint_line: str | None,
    hint_cmd: str | None,
    *,
    hint_only: bool = False,
) -> tuple[str, str] | None:
    """Return `(command, thought)` if deterministic guardrail or hint-only applies."""
    if hint_cmd is None:
        return None
    guardrail = (
        hint_cmd in ("flee", "wake", "stand", "recall", "recover", "sac corpse", "get coins", "toggle", "autoloot", "autogold", "autosac")
        or hint_cmd.lower().startswith(("consider ", "open ", "unlock ", "goto ", "remove "))
        or (hint_line or "").startswith(("Follow path ->", "Dark & ", "Equip better ", "Spare light in bag ->"))
        or (getattr(session, "position", "standing") != "standing" and hint_cmd in ("wait", "score"))
    )
    if not guardrail and not hint_only:
        return None
    tag_prefix = "guardrail" if guardrail and not hint_only else "hint-only"
    return hint_cmd, f"({tag_prefix}: {hint_line})"


def apply_post_llm_guards(
    session: Any,
    cmd: str,
    thought: str,
    note: str,
    hint_cmd: str | None,
) -> tuple[str, str, str]:
    """Run deterministic translation and safety guards on an LLM-proposed command."""
    if (translated := translate_llm_command(cmd)) is not None:
        if (red := guard_redundant_look(session, translated, hint_cmd)) is not None:
            return red, f"(blocked redundant look: {cmd}; {thought})", ""
        return translated, f"(translated natural cmd: {cmd}; {thought})", ""
    guards = (
        ("blocked teleporter cmd", guard_teleporter_command),
        ("blocked invalid cmd", guard_invalid_command),
        ("blocked invalid move", guard_invalid_move),
        ("blocked unneeded consumption", guard_unneeded_consumption),
        ("blocked redundant look", guard_redundant_look),
    )
    for label, guard_fn in guards:
        if (blocked := guard_fn(session, cmd, hint_cmd)) is not None:
            return blocked, f"({label}: {cmd}; {thought})", ""
    return cmd, thought, note
