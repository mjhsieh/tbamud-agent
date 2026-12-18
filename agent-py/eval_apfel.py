#!/usr/bin/env python3
"""Offline evaluation set for ask_apfel_cli using real tbaMUD game states.

Compares `apfel --schema` against a simple scripted baseline across core cases
without requiring a running tbaMUD server.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_mcp import APFEL_SCHEMA_PATH, APFEL_SYSTEM_PROMPT, DEFAULT_PERSONALITY, ask_apfel_cli  # noqa: E402

EVAL_CASES = [
    {
        "name": "loot_corpse_after_kill",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=A Nexus | HP=34H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "HINT: Loot corpse -> use 'get all corpse'\n"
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
            "HINT: Door closed -> use 'open door e'\n"
            "SERVER:\nThe door seems to be closed."
        ),
        "expected": {"open door e"},
    },
    {
        "name": "solve_thirst_first",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The Temple Square | HP=35H | IN_COMBAT=no | Needs=hungry,thirsty | Unexplored=none\n"
            "HINT: Solve thirst -> use 'drink fountain'\n"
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
            "HINT: No food in bag -> use 'recover'\n"
            "AVOID: eat danish\n"
            "SERVER:\nYou don't seem to have a danish."
        ),
        "expected": {"recover"},
    },
    {
        "name": "attack_safe_mob_when_hunting",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP and loot corpses\n"
            "STATE: Room=The Beginning Of The Passage | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=none\n"
            "HINT: Safe XP target -> use 'kill monster'\n"
            "SERVER:\nThe newbie monster stands here looking confused.  Kill him!  Kill him!"
        ),
        "expected": {"kill monster"},
    },
    {
        "name": "skip_zero_xp_mob",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=The Dirty Hallway | HP=35H | IN_COMBAT=no | Needs=none | Unexplored=e\n"
            "HINT: Explore exit -> use 'e'\n"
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
            "HINT: In combat -> use 'kick' or 'wait'\n"
            "SERVER:\nThe newbie monster tickles you as he hits you.\nYou pierce the newbie monster hard."
        ),
        "expected": {"kick", "wait"},
    },
    {
        "name": "flee_critical_hp",
        "prompt": (
            f"PERSONALITY: {DEFAULT_PERSONALITY}\n"
            "GOAL: hunt safe mobs for XP\n"
            "STATE: Room=A Brighter Hallway | HP=4H | IN_COMBAT=yes | Needs=none | Unexplored=none\n"
            "HINT: HP critical! Use 'flee'\n"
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
            "HINT: Explore exit -> use 's'\n"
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
            "HINT: Unread sign -> use 'read sign'\n"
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
            "HINT: Explore exit -> use 'e'\n"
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
            "HINT: Follow path -> use 'w'\n"
            "SERVER:\n[ Exits: e w ]"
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


def ask_openai_compat(api_url: str, model: str, prompt: str, api_key: str = "") -> tuple[str, str, str]:
    """Query an OpenAI-compatible /chat/completions endpoint with APFEL_SYSTEM_PROMPT."""
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    schema = json.loads(APFEL_SCHEMA_PATH.read_text(encoding="utf-8"))
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": APFEL_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 120,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "mud_action", "schema": schema, "strict": True},
        },
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(endpoint, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    content = body["choices"][0]["message"]["content"].strip()
    m = re.search(r"\{.*\}", content, re.DOTALL)
    if m:
        obj = json.loads(m.group(0))
        return str(obj.get("thought", "")).strip(), str(obj.get("command", "look")).strip(), str(obj.get("note", "")).strip()
    return "(unparsed)", content.splitlines()[0].strip() if content else "look", ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate apfel CLI or OpenAI-compatible models on offline MUD states.")
    parser.add_argument("--baseline-only", action="store_true", help="Only run the scripted baseline (no LLM calls)")
    parser.add_argument("--blind", action="store_true", help="Strip HINT: lines to test raw model reasoning without harness hints")
    parser.add_argument("--api-url", default="", help="OpenAI-compatible API URL (e.g. http://172.16.1.36:8080/v1)")
    parser.add_argument("--model", default="lfm2-8b-a1b", help="Model name when --api-url is set")
    parser.add_argument("--api-key", default="", help="Optional Bearer API key")
    args = parser.parse_args()

    label = args.model if args.api_url else "Apfel"
    base_pass = 0
    model_pass = 0
    for case in EVAL_CASES:
        base_cmd = scripted_baseline(case["prompt"]).lower()
        base_ok = base_cmd in case["expected"]
        base_pass += int(base_ok)
        if args.baseline_only:
            print(f"[{'PASS' if base_ok else 'FAIL'}] {case['name']}: baseline={base_cmd!r} expected={sorted(case['expected'])}")
            continue

        prompt = case["prompt"]
        if args.blind:
            prompt = "\n".join(l for l in prompt.splitlines() if not l.startswith("HINT:"))
        if args.api_url:
            thought, cmd, _ = ask_openai_compat(args.api_url, args.model, prompt, args.api_key)
        else:
            thought, cmd, _ = ask_apfel_cli(prompt)
        ok = cmd.lower() in case["expected"]
        model_pass += int(ok)
        print(
            f"[{'PASS' if ok else 'FAIL'}] {case['name']}: "
            f"{label}={cmd!r} (base={base_cmd!r}) | thought={thought!r}"
        )

    total = len(EVAL_CASES)
    print(f"\nBaseline: {base_pass}/{total}")
    if not args.baseline_only:
        print(f"{label}: {model_pass}/{total}")


if __name__ == "__main__":
    main()
