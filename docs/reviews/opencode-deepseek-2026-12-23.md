# Project Review — 2026-12-23 (OpenCode / DeepSeek V4.1 Flash)

Full read of the docs (`README.md`, `docs/README.md`, `handoff.md`, `plan.md`,
`learnings.md`, ADRs, prior reviews) and the Python harness (frontends, tests,
key paths in `mud_lib/` and `mud_mcp.py`), plus a run of
`python3 -m unittest discover -s agent-py -p "test_*.py"` (66 tests, OK, ~7s).

## Verdict

This is a well-engineered, unusually well-documented agent playground with a
healthy separation between deterministic reliability and model judgment. The
hybrid architecture (Python reflexes/hints + LLM only for tactical judgment)
is the right bet, and the tests, telemetry, and ADR/review culture are far
above typical hobby-agent quality. The main threat is not bugs — it is organic
growth: the hint/policy layer and `mud_mcp.py` are accumulating one-off
exceptions, and the eval no longer measures capability. This review is
directional; no specific defects were found in the paths that were read, and
all 66 tests pass.

## What is working

- **Sensible dependency boundary**: stdlib-only, clean layering
  (`telnet.py`, `parser.py`, `memory.py`, `llm.py`, `policy.py`), with thin
  frontends (`mud_mcp.py`, `mud_agent.py`, `dashboard.py`) over one engine.
  `66` tests including socketpair replay tests is more rigor than most agent
  projects carry.
- **Right architectural bet**: safety rules (flee, protected NPCs, vendor
  reserve, hint generation) live outside the LLM, and `flee` / `hint_only`
  bypass the model entirely. `learnings.md` captures the hard-won constraints
  (guardrail triggers, schema minimalism, prompt size) well.
- **Observability & memory**: persistent room graph, NPC roles/alignment,
  zone cards, snippets, rotated `live.log`, `gameplay.jsonl` traces, web
  dashboard with override queue, hot-reloaded `llm.py`/`policy.py`.
- **Documentation culture**: ADRs, dated reviews with a status tracker,
  learnings, handoff, and a single active backlog.
- **Reproducibility**: tbaMUD commit pinned in `server/Dockerfile`, loopback
  bind and named volume in `server/compose.yaml`, no host pollution.

## Concerns

### 1. [Medium] Special-case creep in `policy.py`

`unknown_npc_keyword` relies on a growing `skip_words` tuple, a long
`mob_verbs` regex (`agent-py/mud_lib/policy.py:80-89`), ANSI color heuristics,
and hardcoded `_PROTECTED_NPCS` / `PROTECTED_ITEMS`. Session state keeps
gaining flags (`bag_full`, `practice_pending`, `last_move_dir`, `has_kick`,
`light_out`, `_upgrade_withdraw_active`...), and `prioritized_hint` is a long
chain of `if` blocks each encoding one live failure. It works, but every new
zone or mob means another regex or flag. The "skills layer" item in
`docs/plan.md` is the right fix — promote it from "future" to next.

### 2. [Medium] `mud_mcp.py` is doing too much

`agent-py/mud_mcp.py` is 1117 lines and mixes MCP JSON-RPC transport, session
state, telnet driving, hint plumbing, the autopilot loop, and telemetry. It is
the file most likely to become unmaintainable. Extracting `MudSession` into
`mud_lib/session.py` would pay off before the next feature.

### 3. [Low-Medium] Hardcoded world knowledge

Banking thresholds (`821`/`791` gold for the long sword in
`agent-py/mud_lib/policy.py:209-215`), ATM logic, specific room/NPC names, and
`PROTECTED_ITEMS` (`danish`, `potato`, ...) tie the agent to this Midgaard
instance. That is fine for a single-server pet agent, but the README should
say so explicitly so the scope is not mistaken for general MUD play.

### 4. [Medium] The eval is saturated

`agent-py/eval_apfel.py` has 12 cases and the scripted baseline scores 12/12,
so it mostly detects regressions rather than capability. If `apfel` is meant
to matter, add harder/blind cases or score outcomes (XP/min, deaths) instead
of command match.

### 5. [Low-Medium] Outcome metrics are thin

`HINT adherence` measures obedience, not success. `autopilot` reports
`Stats:` per call, and the repo reports level 7 / 485 rooms in prose, but there
is no automated episode-summary analysis (e.g. over `runs/summaries.jsonl` or
`gameplay.jsonl`) and no dashboard trend metric. Progress is currently asserted
in `handoff.md`, not measured continuously.

### 6. [Low] Docs that will rot

`docs/handoff.md:13` hardcodes `66/66` tests and `docs/handoff.md:14` hardcodes
`Level 7`, `70/105 HP`, `485` rooms, etc. The narrative docs are excellent;
the brittle numbers could be generated from `memory_*.json` / `summaries.jsonl`
or kept only in the handoff as of a dated snapshot.

### 7. [Low] Minor hygiene

- `.gitignore` lists `memory_*.json` and then redundantly re-lists individual
  memory files; `.bak` files are not covered by the glob cleanly.
- `runs/` is ~1.6 MB of live logs (ignored, fine), but `live.log[.1-.5]` plus
  `gameplay.jsonl` and `summaries.jsonl` mean there is no rotation policy for
  the JSONL files.
- Git history shows many small reactive commits ("Handle arbitrary
  closed-door nouns", "Stop ...", "Enforce ..."). Expected for live agent
  play, but it is the same signal as concern #1: patches are landing in the
  hint layer rather than in a reusable skill.

## Suggested sequence

1. Extract `MudSession` out of `agent-py/mud_mcp.py` into `mud_lib/session.py`.
2. Start the declarative `skills/` layer for `recover`, banking, selling, and
   light restock, with replay tests per skill, and shrink the hint `if` chain.
3. Add one outcome-based metric (and rotation) to `runs/summaries.jsonl` and
   surface it in the dashboard; generate or date-stamp the numbers in
   `handoff.md`.
4. Expand the eval beyond hint-following so `apfel` vs. scripted baseline is
   measured on judgment, not just schema compliance.
5. State the tbaMUD-specific scope (prices, NPC names, protected items) in the
   README.
