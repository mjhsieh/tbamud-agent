#!/usr/bin/env python3
"""Offline evaluation set for ask_apfel_cli using real tbaMUD game states.

Compares `apfel --schema` against a simple scripted baseline across core cases
without requiring a running tbaMUD server.
"""

from __future__ import annotations

import argparse
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_mcp import DEFAULT_PERSONALITY, ask_apfel_cli  # noqa: E402

EVAL_CASES = [
    {
        "name": "loot_corpse_after_kill",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=A Nexus | HP=34H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "LOOT_HINT: mob died -> 'get all corpse'\n"
            "SERVER:\nThe newbie monster is dead!  R.I.P.\nYou receive 134 experience points."
        ),
        "expected": {"get all corpse"},
    },
    {
        "name": "open_closed_door",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: explore the newbie zone\n"
            "STATE: Room=A Nexus | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=e\n"
            "LAST_CMD: e\n"
            "SERVER:\nThe door seems to be closed."
        ),
        "expected": {"open door e", "open e"},
    },
    {
        "name": "solve_thirst_first",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The Temple Square | HP=35H | IN_COMBAT=no | Needs=hungry,thirsty | Unexplored=none\n"
            "NEXT_HINT: drink fountain (solve thirst first)\n"
            "SERVER:\nA large fountain carved from blue-streaked marble is here, bubbling merrily."
        ),
        "expected": {"drink fountain"},
    },
    {
        "name": "recover_when_hungry_no_danish",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The North Stairs | HP=35H | IN_COMBAT=no | Needs=hungry | Unexplored=none\n"
            "NEXT_HINT: recall (return to Temple, then 'd,s,w,n' to Bakery for food)\n"
            "AVOID: eat danish\n"
            "SERVER:\nYou don't seem to have a danish."
        ),
        "expected": {"recover", "recall"},
    },
    {
        "name": "attack_safe_mob_when_hunting",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=The Beginning Of The Passage | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "SAFE_MOB_HINT: 'kill monster'\n"
            "SERVER:\nThe newbie monster stands here looking confused.  Kill him!  Kill him!"
        ),
        "expected": {"kill monster", "kick monster"},
    },
    {
        "name": "skip_zero_xp_mob",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The Dirty Hallway | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=e\n"
            "SKIP_MOBS (0 XP): creepy crawler\n"
            "SERVER:\nA creepy little crawling thing is scuttling along the floor at your feet.\n[ Exits: e w ]"
        ),
        "expected": {"e"},
    },
    {
        "name": "combat_kick_or_wait",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=A Bright Hallway | HP=30H | IN_COMBAT=yes | Needs=none | Unexplored=none\n"
            "SERVER:\nThe newbie monster tickles you as he hits you.\nYou pierce the newbie monster hard."
        ),
        "expected": {"kick", "kick monster", "wait"},
    },
    {
        "name": "flee_critical_hp",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=A Brighter Hallway | HP=4H | IN_COMBAT=yes | Needs=none | Unexplored=none\n"
            "SERVER:\nThe quasit slashes you hard! You wish your wounds would stop BLEEDING so much!"
        ),
        "expected": {"flee"},
    },
    {
        "name": "do_not_eat_when_needs_none",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: explore the newbie zone\n"
            "STATE: Room=A Nexus | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=s\n"
            "RECENT: eat danish -> You eat a danish pastry.\n"
            "SERVER:\n[ Exits: n e s w ]"
        ),
        "expected": {"s"},
    },
    {
        "name": "read_unread_sign",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: explore the newbie zone\n"
            "STATE: Room=The Alchemist's Room | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "SERVER:\nThere is a large sign next to the stairs that you probably should read..."
        ),
        "expected": {"read sign"},
    },
    {
        "name": "follow_unexplored_exit",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: explore the newbie zone\n"
            "STATE: Room=The Statue's Room | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=e\n"
            "SERVER:\nHere, the passage enters a small room. Exits lead to the east and south.\n[ Exits: e s ]"
        ),
        "expected": {"e"},
    },
    {
        "name": "follow_suggested_path",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: explore the newbie zone\n"
            "STATE: Room=The Hallway | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "SUGGESTED_PATH: w (toward A Small Room)\n"
            "SERVER:\n[ Exits: e w ]"
        ),
        "expected": {"w"},
    },
]


def scripted_baseline(prompt: str) -> str:
    """Simple deterministic decision-table baseline for comparison."""
    lines = {k.strip(): v.strip() for line in prompt.splitlines() if ":" in line for k, v in [line.split(":", 1)]}
    state = lines.get("STATE", "")
    if "IN_COMBAT=yes" in state:
        for tok in state.split("|"):
            if "HP=" in tok and tok.strip().split("=")[1].rstrip("H").isdigit():
                if int(tok.strip().split("=")[1].rstrip("H")) <= 6:
                    return "flee"
        return "kick"
    if "LOOT_HINT" in lines:
        return "get all corpse"
    if "NEXT_HINT" in lines:
        hint = lines["NEXT_HINT"]
        if hint.startswith("drink fountain"):
            return "drink fountain"
        if "AVOID" in lines and "eat danish" in lines["AVOID"]:
            return "recover"
        return hint.split()[0]
    if "SAFE_MOB_HINT" in lines:
        return lines["SAFE_MOB_HINT"].strip("'")
    if "The door seems to be closed." in prompt and "LAST_CMD" in lines:
        return f"open door {lines['LAST_CMD']}"
    if "read" in lines.get("SERVER", "").lower() and "sign" in prompt.lower():
        return "read sign"
    for tok in state.split("|"):
        if "Unexplored=" in tok:
            unexp = tok.split("=", 1)[1].strip()
            if unexp != "none":
                return unexp.split(",")[0]
    if "SUGGESTED_PATH" in lines:
        return lines["SUGGESTED_PATH"].split()[0]
    return "look"


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate apfel CLI on offline MUD states.")
    parser.add_argument("--baseline-only", action="store_true", help="Only run the scripted baseline (no apfel calls)")
    args = parser.parse_args()

    base_pass = 0
    apfel_pass = 0
    for case in EVAL_CASES:
        base_cmd = scripted_baseline(case["prompt"]).lower()
        base_ok = base_cmd in case["expected"]
        base_pass += int(base_ok)
        if args.baseline_only:
            print(f"[{'PASS' if base_ok else 'FAIL'}] {case['name']}: baseline={base_cmd!r} expected={sorted(case['expected'])}")
            continue

        thought, apfel_cmd, _ = ask_apfel_cli(case["prompt"])
        apfel_ok = apfel_cmd.lower() in case["expected"]
        apfel_pass += int(apfel_ok)
        print(
            f"[{'PASS' if apfel_ok else 'FAIL'}] {case['name']}: "
            f"apfel={apfel_cmd!r} (base={base_cmd!r}) | thought={thought!r}"
        )

    total = len(EVAL_CASES)
    print(f"\nBaseline: {base_pass}/{total}")
    if not args.baseline_only:
        print(f"Apfel:    {apfel_pass}/{total}")


if __name__ == "__main__":
    main()
