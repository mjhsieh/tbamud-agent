# Quick Review — 2026-12-24 (agy / Claude Sonnet 5.5)

Shallow first-pass review at `4be49ef`. Based on the README, the file layout, line counts, the git log, `.gitignore` and the latest OpenCode review. I did not run the tests or the live game, and I did not read the code in depth.

## Verdict

A well-engineered hobby project, more disciplined than most. It is tightly coupled to one pinned world (tbaMUD / Midgaard) and one setup (local Docker, Apple `apfel`).

## What it is

A stdlib-only Python harness that exposes a local tbaMUD server to LLMs over MCP. A tactical layer delegates turns to `apfel`. Deterministic guardrails sit between the model and the game. The code is about 8k lines, 2.6k of them tests.

## Strengths

- **Architecture:** clean module split (`telnet`, `parser`, `session`, `policy`, `memory`, `skills`, `advisor`). The deterministic command boundary (ADR 0004) suits a small on-device model.
- **Documentation:** ADRs in `docs/decisions/`, plus `learnings.md`, `handoff.md` and `plan.md`. The cross-model review trail and the retired Swift agent (ADR 0003) show real iteration.
- **Testing and measurement:** 109 tests, an `eval_apfel.py` benchmark (apfel 10/13 vs a 5/13 baseline), and live telemetry such as revisit ratio.
- **Hygiene:** runtime memory, logs and `.bak` files are gitignored.

## Concerns

1. **Large files:** `mud_lib/session.py` is about 1.1k lines. `test_mud_harness.py` is a single 2.6k-line file and should be split by module.
2. **Hard-coded world knowledge:** the 791g sword threshold, protected items, and NPC and zone lists are baked into code. This is acceptable for a pinned world (the README says so) but limits reuse.
3. **Possible duplication:** `mud_agent.py` and `mud_mcp.py` drive similar loops, and earlier reviews already noted drift between them.
4. **Stray files:** `docs/.plan.md.swp` is a vim swap file. One `memory_*` file is tracked in git despite the ignore rule (`git ls-files | grep memory` returns 1).
5. **Open edge-state problem:** per the 2026-12-24 OpenCode review, ontology `edge_meta` and the older `failed`-edge list disagree on whether a locked edge can reopen. This risks subtle navigation bugs.
6. **Documentation volume:** there are many review documents, and they will go stale. Consider archiving older ones.

## Suggested next steps

1. Remove the `.swp` file and the tracked memory file.
2. Unify the locked-edge logic (`edge_meta` vs `failed`).
3. Split `session.py` and the test file.
4. Move world-specific constants into data files under `agent-py/skills/`.

## Not covered (candidates for a deeper pass)

- `session.py` and `policy.py` guardrail logic
- `mud_agent.py` vs `mud_mcp.py` duplication
- Test quality and coverage
- Security and robustness of the telnet parsing
