"""Prompt assembly and ontology-lesson rendering for tbaMUD LLM turns."""

from __future__ import annotations

import re

from mud_lib.goals import format_goal_spec, parse_goal
from mud_lib.guards import (
    DEFAULT_PERSONALITY,
    LEGACY_DEFAULT_PERSONALITIES,
    _NEEDS_NONE_OVERRIDE,
    extract_hint_command,
)
from mud_lib.llm import sanitize_for_apfel
from mud_lib.parser import is_in_combat, parse_score_stats, truncate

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
    ]
    if (goal_line := format_goal_spec(parse_goal(eff_goal, memory=session.memory), session)) is not None:
        lines.append(goal_line)
    lines.append(
        f"STATE: Room={clean(session.current_room or 'Unknown')} | HP={hp_str} | IN_COMBAT={in_combat} | Needs={session._needs_label()} | Food={session.food_status} | Teleporter={'yes' if has_teleporter else 'no'} | Unexplored={','.join(unexplored) or 'none'}"
    )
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
    if (single_hint := session._prioritized_hint(unexplored, hint, stats, failed)) is not None:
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
                session._prioritized_hint(unexplored, hint, stats, failed),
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
