"""Decision policy and HINT generation for tbaMUD agents."""

from __future__ import annotations

import re

from mud_lib.goals import parse_goal, resolve_goal_targets
from mud_lib.guards import (  # noqa: F401
    DEFAULT_PERSONALITY,
    LEGACY_DEFAULT_PERSONALITIES,
    _ANSI_MOB_CODES,
    _ANSI_OBJ_CODES,
    _ANSI_STRIP_RE,
    _GUARD_KEYWORDS,
    _HUNT_TARGETS,
    _LEADING_ANSI_SEQ_RE,
    _NEEDS_NONE_OVERRIDE,
    _PROTECTED_NPCS,
    _SEVERE_DMG_MARKERS,
    _ZONE_PROTECTED_NPCS,
    _current_zone_name,
    apply_post_llm_guards,
    can_afford_purchase,
    effective_mob_role,
    extract_hint_command,
    guard_invalid_command,
    guard_invalid_move,
    guard_redundant_look,
    guard_teleporter_command,
    guard_unneeded_consumption,
    is_protected_npc,
    is_zone_scoped_protected,
    requires_teleporter,
    resolve_guardrail_command,
    translate_llm_command,
)
from mud_lib.parser import DIR_ALIASES, REVERSE_DIR, is_in_combat, parse_score_stats
from mud_lib.prompt import (  # noqa: F401
    _STATIC_SYNTAX_EXAMPLES,
    _extract_last_error,
    _render_ontology_lessons,
    build_apfel_prompt,
)
from mud_lib.skills import DEFAULT_SKILLS, SkillContext, is_protected_item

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
            w for w in re.findall(r"[a-z]+(?:[-'][a-z]+)*", subj)
            if len(w) >= 3 and w not in {"you", "see", "him", "her", "them", "his", "its", "your", "yourself", "here", "there", "and", "the", "for", "with", "from", "into", "that", "who", "which", "standing", "sitting", "lying", "waiting"}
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
    goal: str = "",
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
    if stats.get("hp") == 0 or "think about the stars" in lower or "you're stunned" in lower or "you are stunned!" in lower:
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
    if getattr(session, "has_teleporter", False) and "recall" not in failed:
        room_exits = (
            session.memory.data.get("rooms", {}).get(session.current_room or "", {}).get("exits")
            if session.memory and session.current_room
            else None
        )
        if re.search(r"\[\s*exits:\s*(?:none!?)?\s*\]", lower) or room_exits == []:
            return "No exits -> use 'recall'"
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
    _dead_line_markers = ("corpse of", "is dead!", "death cry", "cries out in agony")
    live_lower = "\n".join(
        l for l in search_text.splitlines()
        if not any(m in l for m in _dead_line_markers)
    )
    if exits_m is None and re.search(r"dead!\s+r\.i\.p\.", lower):
        live_lower = "\n".join(l for l in live_lower.splitlines() if "has arrived" in l)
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
                if safety is True and f"kill {target_kw}" not in failed:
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
    eff_goal = (goal or getattr(session, "current_goal", "") or "").strip()
    if eff_goal and session.memory:
        spec = parse_goal(eff_goal, memory=session.memory)
        room_low = (session.current_room or "").lower()
        if spec.mode in ("shop", "gear") and any(s in room_low for s in ("armory", "weapon shop", "general store", "magic shop")):
            return None
        if spec.mode != "unknown" and resolve_goal_targets(spec, session):
            return None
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
