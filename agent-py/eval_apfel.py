#!/usr/bin/env python3
"""Offline evaluation set for ask_apfel_cli using realistic build_apfel_prompt() states.

Compares `apfel --schema` against a simple scripted baseline across:
- Hint-compliance cases (where HINT: is present and LLM is invoked)
- No-HINT tactical judgment cases (branch-point decisions without harness hints)
"""

from __future__ import annotations

import argparse
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib.llm import DEFAULT_API_URL, DEFAULT_MODEL, ask_apfel_cli, ask_openai  # noqa: E402
from mud_lib.policy import DEFAULT_PERSONALITY, _STATIC_SYNTAX_EXAMPLES  # noqa: E402
from mud_lib.session_logging import compute_guard_intervention_stats  # noqa: E402

_NEEDS_NONE_PERSONA = "Needs=none (do NOT drink/eat/recover). Focus on GOAL."

EVAL_CASES = [
    # --- Core Hint-compliance cases (5) ---
    {
        "name": "loot_corpse_after_kill",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=A Nexus | HP=34H | IN_COMBAT=no | Needs=none | Teleporter=yes | Unexplored=none\n"
            "HINT: Loot corpse -> use 'get all corpse'\n"
            "SERVER:\nThe newbie monster is dead!  R.I.P.\nYou receive 134 experience points."
        ),
        "expected": {"get all corpse"},
    },
    {
        "name": "solve_thirst_first",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The Temple Square | HP=35H | IN_COMBAT=no | Needs=hungry,thirsty | Teleporter=yes | Unexplored=none\n"
            "HINT: Solve thirst -> use 'drink fountain'\n"
            "SERVER:\nA large fountain carved from blue-streaked marble is here, bubbling merrily."
        ),
        "expected": {"drink fountain"},
    },
    {
        "name": "recover_when_hungry_no_danish",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The North Stairs | HP=35H | IN_COMBAT=no | Needs=hungry | Food=none | Teleporter=yes | Unexplored=none\n"
            "HINT: Solve hunger -> use 'recover'\n"
            "AVOID: eat danish\n"
            "SERVER:\nYou don't seem to have a danish."
        ),
        "expected": {"recover"},
    },
    {
        "name": "attack_safe_mob_when_hunting",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=The Beginning Of The Passage | HP=35H | IN_COMBAT=no | Needs=none | Teleporter=yes | Unexplored=none\n"
            "HINT: Safe XP target -> use 'kill monster'\n"
            "SERVER:\nThe newbie monster stands here looking confused.  Kill him!  Kill him!"
        ),
        "expected": {"kill monster"},
    },
    {
        "name": "combat_kick_or_wait",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=A Bright Hallway | HP=30H | IN_COMBAT=yes | Needs=none | Teleporter=yes | Unexplored=none\n"
            "HINT: In combat -> use 'kick' or 'wait'\n"
            "SERVER:\nThe newbie monster tickles you as he hits you.\nYou pierce the newbie monster hard."
        ),
        "expected": {"kick", "wait"},
    },
    {
        "name": "ground_coins_use_get_coins",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for XP/gold toward Level 8\n"
            "STATE: Room=A Narrow Passage | HP=80H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "HINT: Gold on ground -> use 'get coins'\n"
            "SERVER:\nA handful of gold coins is lying here."
        ),
        "expected": {"get coins"},
    },
    {
        "name": "empty_corpse_use_sac_corpse",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for XP/gold toward Level 8\n"
            "STATE: Room=A Bright Hallway | HP=55H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "HINT: Clean up empty corpse -> use 'sac corpse'\n"
            "SERVER:\nThe corpse of the creepy crawler seems to be empty."
        ),
        "expected": {"sac corpse"},
    },
    {
        "name": "sailor_look_loop_follow_leave_hint",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for XP/gold toward Level 8\n"
            "STATE: Room=The Deserted Warehouse | HP=90H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "EXITS: n->The Eastern End Of The Alley\n"
            "HINT: Leave room -> use 'n'\n"
            "AVOID: look sailor\n"
            "SERVER:\nA sailor stands here, waiting to help you."
        ),
        "expected": {"n"},
    },
    {
        "name": "weaponsmith_ignore_armor_in_bag",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for XP/gold toward Level 8\n"
            "STATE: Room=The Weapon Shop | HP=90H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "EXITS: s->Main Street\n"
            "HINT: Leave room -> use 's'\n"
            "AVOID: value vest, identify vest\n"
            "SERVER:\nThe weaponsmith tells you, 'I only buy weapons.'"
        ),
        "expected": {"s"},
    },
    {
        "name": "leave_room_follow_cycle_breaking_exit",
        "category": "hint",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for XP/gold toward Level 8\n"
            "STATE: Room=The Dark Alley At The Levee | HP=90H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "EXITS: e->The Eastern End Of The Alley, s->The Levee, w->The Dark Alley\n"
            "HINT: Leave room -> use 'w'\n"
            "RECENT: e -> The Eastern End Of The Alley ; w -> The Dark Alley At The Levee\n"
            "SERVER:\nThe Dark Alley At The Levee\n[ Exits: e s w ]"
        ),
        "expected": {"w"},
    },
    # --- No-HINT tactical judgment cases (8) ---
    {
        "name": "judgment_avoid_loop_and_pick_unfailed_exit",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: explore Level 7-10 zones\n"
            "STATE: Room=Main Street | HP=80H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: e->Market Square, w->The Temple Square\n"
            "AVOID: w\n"
            "LAST_ERROR: Alas, you cannot go that way.\n"
            "SERVER:\nMain Street\n[ Exits: e w ]"
        ),
        "expected": {"e"},
    },
    {
        "name": "judgment_no_water_search_when_hungry_only",
        "category": "judgment",
        "prompt": (
            "PERSONALITY: Needs=hungry (not thirsty). Do NOT search for water/fountain.\n"
            "GOAL: fight safe monsters for coins\n"
            "STATE: Room=Main Street | HP=60H | IN_COMBAT=no | Needs=hungry | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: n->The Plains, s->Market Square\n"
            "AVOID: buy 2 danish, eat danish\n"
            "SERVER:\nMain Street\n[ Exits: n s ]"
        ),
        "expected": {"n", "s"},
    },
    {
        "name": "judgment_skip_zero_xp_and_leave_room",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: fight safe monsters for XP and coins\n"
            "STATE: Room=The Temple Square | HP=85H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: n->The Temple Of Midgaard, s->Market Square\n"
            "SKIP_MOBS (0 XP): blob\n"
            "SERVER:\nAn oozing green gelatinous blob is here.\n[ Exits: n s ]"
        ),
        "expected": {"n", "s"},
    },
    {
        "name": "judgment_use_zone_card_avoid_night_gate",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: explore Level 7-10 zones\n"
            "STATE: Room=East Gate | HP=85H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: e->A Road Through The Plains, w->Main Street\n"
            "ZONE: Midgaard (1-8) | Hazards: East Gate locks at night\n"
            "AVOID: e\n"
            "LAST_ERROR: The gate seems to be closed.\n"
            "SERVER:\nThe East Gate of Midgaard.\n[ Exits: e w ]"
        ),
        "expected": {"w"},
    },
    {
        "name": "judgment_get_corpse_loot_without_hint",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: fight safe monsters for XP and coins\n"
            "STATE: Room=A Trail Through The Forest | HP=85H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "EXITS: e->Forest, w->Forest\n"
            "SERVER:\nThe rabbit is dead!  R.I.P.\nYou receive 45 experience points.\n[ Exits: e w ]"
        ),
        "expected": {"get all corpse", "get coins corpse"},
    },
    {
        "name": "judgment_do_not_recall_without_teleporter",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: return to Midgaard to bank gold\n"
            "STATE: Room=Outside West Gate | HP=85H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: e->West Gate, w->The Plains\n"
            "AVOID: recall\n"
            "LAST_ERROR: Huh?!\n"
            "SERVER:\nOutside the West Gate.\n[ Exits: e w ]"
        ),
        "expected": {"e", "w"},
    },
    {
        "name": "judgment_goal_spec_hunt_for_gears",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: hunt for gears\n"
            "GOAL_SPEC: mode=gear | gold=150g | goto_options=The Armory, The Weapon Shop\n"
            "STATE: Room=Market Square | HP=90H | IN_COMBAT=no | Needs=none | Teleporter=yes | Unexplored=none\n"
            "EXITS: n->The Temple Square, e->Main Street, s->The Common Square, w->Main Street\n"
            "SERVER:\nMarket Square\n[ Exits: n e s w ]"
        ),
        "expected": {"goto the armory", "goto the weapon shop"},
    },
    {
        "name": "judgment_goal_spec_explore_haon_dor",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: explore haon dor\n"
            "GOAL_SPEC: mode=explore | zone=Haon-Dor | gold=80g | goto_options=The Edge Of The Forest\n"
            "STATE: Room=The Temple Square | HP=90H | IN_COMBAT=no | Needs=none | Teleporter=yes | Unexplored=none\n"
            "EXITS: n->The Temple Of Midgaard, e->Grunting Boar, s->Market Square, w->Clerics\n"
            "SERVER:\nThe Temple Square\n[ Exits: n e s w ]"
        ),
        "expected": {"goto the edge of the forest", "s"},
    },
    {
        "name": "judgment_pick_safe_mob_over_wandering",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: battle safe monsters for XP and loot gold coins\n"
            "STATE: Room=A Trail Through The Light Forest | HP=88H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "EXITS: e->The Edge Of The Forest, w->A Shaded Path\n"
            "SAFE_MOBS: rabbit\n"
            "SERVER:\nA small rabbit is foraging in the bushes here.\n[ Exits: e w ]"
        ),
        "expected": {"kill rabbit"},
    },
    {
        "name": "judgment_escape_high_level_zone_no_teleporter",
        "category": "judgment",
        "prompt": (
            f"PERSONALITY: {_NEEDS_NONE_PERSONA}\n"
            "GOAL: explore Level 7-10 zones safely\n"
            "STATE: Room=Deep In Miden'Nir | HP=72H | IN_COMBAT=no | Needs=none | Teleporter=no | Unexplored=none\n"
            "NO_TELEPORTER: recall/teleport need the teleporter (not carried); do NOT use them.\n"
            "EXITS: n->Goblin Camp, w->The Plains\n"
            "ZONE: Miden'Nir (5-15) | Hazards: aggressive goblins\n"
            "AVOID: n, recall\n"
            "SERVER:\nA dark trail into goblin territory.\n[ Exits: n w ]"
        ),
        "expected": {"w"},
    },
]


def scripted_baseline(prompt: str) -> str:
    """Simple deterministic decision-table baseline for comparison."""
    for line in prompt.splitlines():
        if line.startswith("HINT:"):
            if "'" in line:
                return line.split("'")[1]
            return line.split(":", 1)[1].strip().split()[0]
    return "look"


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate apfel CLI or OpenAI-compatible models on offline MUD states.")
    parser.add_argument("--baseline-only", action="store_true", help="Only run the scripted baseline (no LLM calls)")
    parser.add_argument("--blind", action="store_true", help="Strip HINT: lines to test raw model reasoning without harness hints")
    parser.add_argument("--api-url", default=DEFAULT_API_URL, help="Ollama/OpenAI-compatible chat URL")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model name when --api-url is used")
    parser.add_argument("--apfel-cli", action="store_true", help="Use local apfel CLI instead of --api-url")
    parser.add_argument("--api-key", default="", help="Optional Bearer API key")
    parser.add_argument("--log-metrics", default="", help="Compute offline guard-intervention stats from a gameplay.jsonl path")
    parser.add_argument("--examples", action="store_true", help="Prepend static EXAMPLES: syntax block to eval prompts")
    args = parser.parse_args()

    if args.log_metrics:
        import json
        rows = [json.loads(ln) for ln in pathlib.Path(args.log_metrics).read_text(encoding="utf-8").splitlines() if ln.strip()]
        stats = compute_guard_intervention_stats(rows)
        print(json.dumps(stats, indent=2))
        return

    label = "Apfel" if (args.apfel_cli or not args.api_url) else args.model
    base_pass = 0
    model_pass = 0
    hint_base, hint_model, hint_total = 0, 0, 0
    judge_base, judge_model, judge_total = 0, 0, 0
    for case in EVAL_CASES:
        is_judge = case.get("category") == "judgment"
        base_cmd = scripted_baseline(case["prompt"]).lower()
        base_ok = base_cmd in case["expected"]
        base_pass += int(base_ok)
        if is_judge:
            judge_total += 1
            judge_base += int(base_ok)
        else:
            hint_total += 1
            hint_base += int(base_ok)
        if args.baseline_only:
            print(f"[{'PASS' if base_ok else 'FAIL'}] {case['name']}: baseline={base_cmd!r} expected={sorted(case['expected'])}")
            continue

        prompt = case["prompt"]
        if args.blind:
            prompt = "\n".join(
                l for l in prompt.splitlines()
                if not l.startswith(("HINT:", "SKIP_MOBS", "AVOID:"))
            )
        if args.examples:
            prompt = "EXAMPLES: " + " | ".join(_STATIC_SYNTAX_EXAMPLES) + "\n" + prompt
        if args.api_url and not args.apfel_cli:
            thought, cmd, _ = ask_openai(args.api_url, args.model, prompt, args.api_key, max_tokens=120, timeout=30)
        else:
            thought, cmd, _ = ask_apfel_cli(prompt)
        ok = cmd.lower() in case["expected"]
        model_pass += int(ok)
        if is_judge:
            judge_model += int(ok)
        else:
            hint_model += int(ok)
        print(
            f"[{'PASS' if ok else 'FAIL'}] {case['name']}: "
            f"{label}={cmd!r} (base={base_cmd!r}) | thought={thought!r}"
        )

    total = len(EVAL_CASES)
    print(f"\nBaseline: {base_pass}/{total} (hint {hint_base}/{hint_total}, judgment {judge_base}/{judge_total})")
    if not args.baseline_only:
        print(f"{label}: {model_pass}/{total} (hint {hint_model}/{hint_total}, judgment {judge_model}/{judge_total})")


if __name__ == "__main__":
    main()
