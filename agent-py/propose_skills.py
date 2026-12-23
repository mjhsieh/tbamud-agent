#!/usr/bin/env python3
"""Offline skill synthesis over runs/gameplay.jsonl gated by schema and unittest replay tests."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import re
import subprocess
import sys
import urllib.request
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib.llm import find_apfel_bin  # noqa: E402
from mud_lib.skills import RecipeSkill, SkillContext, SKILLS_DIR, load_skills_from_dir  # noqa: E402

DEFAULT_GAMEPLAY_LOG = HERE / "runs" / "gameplay.jsonl"
CANDIDATES_DIR = SKILLS_DIR / "candidates"

PROPOSAL_SYSTEM_PROMPT = (
    "Propose one declarative tbaMUD RecipeSkill JSON object for a recurring gameplay friction pattern.\n"
    "Return ONLY valid JSON with keys: kind ('recipe'), name (snake_case), priority (15-95), "
    "in_combat (false or null), room_contains (lowercase substring or ''), "
    "text_contains (list of 1-2 lowercase substrings), "
    "hint (MUST include \"use '<cmd>'\"). "
    "If hint uses 'recall' or 'teleport', set requires_attr to 'has_teleporter'.\n"
    'Example: {"kind":"recipe","name":"east_gate_closed","priority":75,"in_combat":false,'
    '"room_contains":"outside the east gate","text_contains":["seems to be closed"],'
    '"requires_attr":"has_teleporter","hint":"Gate locked at night -> use \'recall\'"}'
)


def mine_gameplay_patterns(gameplay_log: pathlib.Path, min_count: int = 3) -> list[dict[str, Any]]:
    """Mine recurring room+output friction patterns from runs/gameplay.jsonl."""
    if not gameplay_log.exists():
        return []
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for raw in gameplay_log.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        room = str(rec.get("room") or "").strip()
        cmd = str(rec.get("cmd") or "").strip().lower()
        out = str(rec.get("output") or "").strip()
        hint = rec.get("hint")
        if not room or not out:
            continue
        # Focus on turns where no hint was active or where the same room+cmd+output repeated.
        sig = ""
        low = out.lower()
        for marker in (
            "alas, you cannot go that way",
            "seems to be closed",
            "in your dreams, or what?",
            "it is pitch black",
            "you don't seem to have",
            "no money",
        ):
            if marker in low:
                sig = marker
                break
        if not sig and hint is None:
            sig = f"no_hint:{cmd}"
        if sig:
            grouped[(room, sig)].append(rec)

    patterns: list[dict[str, Any]] = []
    for (room, sig), recs in sorted(grouped.items(), key=lambda kv: len(kv[1]), reverse=True):
        if len(recs) < min_count:
            continue
        patterns.append({
            "room": room,
            "signature": sig,
            "count": len(recs),
            "cmds": sorted({str(r.get("cmd") or "").strip() for r in recs if r.get("cmd")}),
            "sample_output": str(recs[-1].get("output") or "")[:400],
        })
    return patterns


def validate_candidate_recipe(spec: Any, existing_names: set[str]) -> tuple[bool, str]:
    """Validate candidate RecipeSkill JSON structure and safety invariants."""
    if not isinstance(spec, dict):
        return False, "candidate must be a JSON object"
    if spec.get("kind") != "recipe":
        return False, "kind must be 'recipe'"
    name = str(spec.get("name") or "").strip()
    if not re.match(r"^[a-z][a-z0-9_]{2,40}$", name):
        return False, f"invalid recipe name: {name!r}"
    if name in existing_names:
        return False, f"recipe {name!r} already exists"
    prio = spec.get("priority")
    if not isinstance(prio, int) or not (15 <= prio <= 95):
        return False, f"priority must be int in 15..95 (got {prio!r})"
    hint = str(spec.get("hint") or "").strip()
    m = re.search(r"use '([^']+)'", hint, re.IGNORECASE)
    if not m:
        return False, "hint must contain \"use '<cmd>'\""
    cmd = m.group(1).strip().lower()
    requires_teleporter = cmd == "recall" or cmd == "teleport" or cmd.startswith("teleport ")
    if requires_teleporter and spec.get("requires_attr") != "has_teleporter":
        return False, "recall/teleport hint must set requires_attr='has_teleporter'"
    room_contains = str(spec.get("room_contains") or "").strip()
    text_contains = spec.get("text_contains") or []
    if not room_contains and not text_contains:
        return False, "recipe must specify room_contains or text_contains"
    return True, "ok"


def gate_candidate_with_replay(spec: dict[str, Any], pattern: dict[str, Any]) -> tuple[bool, str]:
    """Verify the candidate fires on its mined pattern, skips unrelated rooms, and passes unittest."""
    skill = RecipeSkill(spec)
    sample_ctx = SkillContext(
        lower=pattern["sample_output"].lower(),
        in_combat=False,
        stats={},
        failed=[],
    )

    class _DummySession:
        current_room = pattern["room"]

    if skill.hint(_DummySession(), sample_ctx) is None:
        return False, "candidate did not match its own mined sample_output/room"

    unrelated_ctx = SkillContext(lower="you are standing in an empty void.", in_combat=False, stats={}, failed=[])
    unrelated_session = type("_Unrelated", (), {"current_room": "Unrelated Void [n]"})()
    if skill.hint(unrelated_session, unrelated_ctx) is not None:
        return False, "candidate matched unrelated room/output"
    return True, "ok"


def run_unittest_gate() -> bool:
    """Run the full agent-py unittest suite and return True iff all tests pass."""
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(HERE), "-p", "test_*.py", "-q"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def propose_recipe_dry_run(pattern: dict[str, Any]) -> dict[str, Any]:
    """Deterministic offline proposal for testing without invoking an LLM."""
    room_title = pattern["room"].split(" | ", 1)[0].strip()
    slug = re.sub(r"[^a-z0-9]+", "_", room_title.lower()).strip("_")[:24] or "room"
    sig = pattern["signature"]
    text_tok = sig.replace("no_hint:", "") if sig.startswith("no_hint:") else sig
    return {
        "kind": "recipe",
        "name": f"auto_{slug}",
        "priority": 75,
        "in_combat": False,
        "room_contains": room_title.lower(),
        "text_contains": [text_tok.lower()] if text_tok else [],
        "hint": "Leave friction room -> use 'goto The Temple Square'",
    }


def propose_recipe_apfel(pattern: dict[str, Any]) -> dict[str, Any]:
    """Ask local apfel CLI to synthesize a candidate RecipeSkill JSON object."""
    prompt = (
        f"Room: {pattern['room']}\n"
        f"Pattern: {pattern['signature']} (count={pattern['count']}, cmds={pattern['cmds']})\n"
        f"Sample output:\n{pattern['sample_output']}"
    )
    proc = subprocess.run(
        [find_apfel_bin(), "-s", PROPOSAL_SYSTEM_PROMPT, "--temperature", "0.2", "--max-tokens", "220", "-q", prompt],
        text=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"apfel exited {proc.returncode}")
    m = re.search(r"\{.*\}", proc.stdout, re.DOTALL)
    if not m:
        raise RuntimeError("apfel did not return JSON")
    return json.loads(m.group(0))


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthesize and gate candidate skills/*.json from runs/gameplay.jsonl.")
    parser.add_argument("--log", type=pathlib.Path, default=DEFAULT_GAMEPLAY_LOG)
    parser.add_argument("--min-count", type=int, default=3)
    parser.add_argument("--max-proposals", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true", help="Use deterministic heuristic instead of apfel CLI")
    parser.add_argument("--promote", action="store_true", help="Write passing recipes directly to agent-py/skills/")
    args = parser.parse_args()

    patterns = mine_gameplay_patterns(args.log, min_count=args.min_count)
    if not patterns:
        print(f"No recurring patterns (min_count={args.min_count}) in {args.log}.")
        return

    existing_names = {sk.name for sk in load_skills_from_dir().skills}
    out_dir = SKILLS_DIR if args.promote else CANDIDATES_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    accepted = 0
    for pat in patterns[: args.max_proposals]:
        spec = propose_recipe_dry_run(pat) if args.dry_run else propose_recipe_apfel(pat)
        ok_schema, reason = validate_candidate_recipe(spec, existing_names)
        if not ok_schema:
            print(f"[REJECT schema] {pat['room']}: {reason}")
            continue
        ok_replay, reason = gate_candidate_with_replay(spec, pat)
        if not ok_replay:
            print(f"[REJECT replay] {spec['name']}: {reason}")
            continue
        target = out_dir / f"{spec['name']}.json"
        target.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
        if args.promote and not run_unittest_gate():
            target.unlink(missing_ok=True)
            print(f"[ROLLBACK unittest] {spec['name']} failed unittest gate")
            continue
        existing_names.add(spec["name"])
        accepted += 1
        print(f"[ACCEPTED -> {target}] {spec['name']} (from {pat['count']}x {pat['signature']})")

    print(f"Done: {accepted} candidate skill(s) accepted.")


if __name__ == "__main__":
    main()
