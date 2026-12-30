"""Minimal strategic advisor POC: feeds apfel compact multi-turn context on stalls."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

from mud_lib.goals import format_goal_spec, parse_goal
from mud_lib.llm import find_apfel_bin, sanitize_for_apfel
from mud_lib.parser import parse_score_stats

ADVISOR_SYSTEM_PROMPT = (
    "You are a strategic MUD advisor reviewing a stalled player.\n"
    "Given state, top-yield mobs, recent deaths, and recent steps, suggest a better short goal "
    "or a mapped room to travel to (e.g. 'The Edge Of The Forest', 'The Plains', 'The Grand Sewer', 'The Temple Square').\n"
    "Return ONLY JSON: {\"goal\": \"<short tactical goal>\", \"goto\": \"<room name or empty>\", \"reason\": \"<1 short sentence>\"}."
)


def should_advise(steps_since_progress: int, interval: int = 8) -> bool:
    """Return True when enough turns have passed without XP, gold, or new rooms."""
    return steps_since_progress >= interval


def build_advisor_prompt(session: Any, goal: str, recent_trace: list[str]) -> str:
    """Build a compact multi-turn strategic brief for the advisor."""
    stats = parse_score_stats(getattr(session, "last_output", ""))
    hp = stats.get("hp", "?")
    mv = stats.get("mv", "?")
    lines = [
        f"CURRENT_GOAL: {goal}",
        f"PLAYER: L{getattr(session, 'level', 1)} | Room={getattr(session, 'current_room', None) or 'Unknown'} | HP={hp} | MV={mv} | Gold={getattr(session, 'gold', 0)} | Bank={getattr(session, 'bank_gold', 0)} | Needs={session._needs_label()}",
    ]
    mem = getattr(session, "memory", None)
    if (goal_line := format_goal_spec(parse_goal(goal, memory=mem), session)) is not None:
        lines.insert(1, goal_line)
    if mem is not None:
        if hasattr(mem, "find_zone_card") and (zcard := mem.find_zone_card(session.current_room)) is not None:
            lines.append(f"ZONE: {zcard.get('name', '?')} ({zcard.get('levels', '?')})")
        yields = mem.data.get("mob_yield", {})
        if yields:
            top = sorted(
                ((m, v["total_xp"] // max(1, v["kills"]), v["total_gold"] // max(1, v["kills"])) for m, v in yields.items() if v.get("kills", 0) > 0),
                key=lambda item: item[1],
                reverse=True,
            )[:3]
            if top:
                lines.append("TOP_YIELD_MOBS: " + ", ".join(f"{m} (~{xp}xp/{g}g)" for m, xp, g in top))
        deaths = mem.data.get("deaths", [])
        if deaths:
            d = deaths[-1]
            lines.append(f"LAST_DEATH: {d.get('room', '?')} ({sanitize_for_apfel(str(d.get('killer_hint', '')))})")
    if recent_trace:
        lines.append("RECENT_STEPS:\n" + "\n".join(sanitize_for_apfel(s) for s in recent_trace[-6:]))
    return "\n".join(lines)


def advise_goal_apfel(
    session: Any,
    goal: str,
    recent_trace: list[str],
    apfel_bin: str | None = None,
    timeout: int = 20,
) -> tuple[str, str | None, str]:
    """Ask apfel for a strategic course correction; return (new_goal, optional_goto_cmd, reason)."""
    prompt = build_advisor_prompt(session, goal, recent_trace)
    try:
        binary = apfel_bin or find_apfel_bin()
        proc = subprocess.run(
            [
                binary,
                "-s", ADVISOR_SYSTEM_PROMPT,
                "--temperature", "0.2",
                "--max-tokens", "140",
                "-q",
                prompt,
            ],
            text=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return goal, None, ""
        m = re.search(r"\{.*\}", proc.stdout, re.DOTALL)
        if not m:
            return goal, None, ""
        obj = json.loads(m.group(0))
        new_goal = str(obj.get("goal") or "").strip() or goal
        goto_target = str(obj.get("goto") or "").strip()
        reason = str(obj.get("reason") or "").strip()
        goto_cmd: str | None = None
        if goto_target and getattr(session, "memory", None) is not None:
            reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else None
            if session.memory.find_path(session.current_room or "", goto_target, satisfied_reqs=reqs) is not None:
                goto_cmd = f"goto {goto_target}"
        return new_goal, goto_cmd, reason
    except (OSError, RuntimeError, subprocess.SubprocessError, json.JSONDecodeError, TypeError, AttributeError):
        return goal, None, ""
