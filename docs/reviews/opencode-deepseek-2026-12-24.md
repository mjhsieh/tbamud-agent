# Follow-up Review — 2026-12-24 (OpenCode / DeepSeek V4.1 Flash)

Combined review after handing off at `62c0b1c`: assessment of the changes that
landed through `dc6cc70`, plus `agy`'s final `docs/plan.md` / `docs/handoff.md`
refresh in `1040b83`. Inspected the diffs from `62c0b1c..1040b83`, ran
`python3 -m unittest discover -s agent-py -p "test_*.py"` (**109/109 passing**),
ran `agent-py/eval_apfel.py` (**Apfel 10/13** vs **baseline 5/13**; hint
5/5, judgment 5/8), and inspected `runs/gameplay.jsonl`, `runs/summaries.jsonl`,
`runs/live.log`, and `memory_agy.json`. No code changes were made for this
review.

## Verdict

The direction since the handoff is sound, and the live outcome improved
materially. The recovery/stall/oscillation fixes moved Agy from 60-turn runs
stuck at `0 XP` / `97–98%` revisit across 2–3 rooms to a 60-turn run with
`+1216 XP`, `+50 gold`, 1 kill, 11 unique rooms, and `83.3%` revisit. The test
suite grew from 97 to 109 and covers the new guards and recovery behavior.

The main remaining gaps are not architectural. They are: (1) one deterministic
guardrail (`recover`) is still not enforced, (2) the new ontology `edge_meta`
and the older `failed`-edge list disagree about whether a locked edge can ever
reopen, and (3) the latest two commits have not been live-validated. The
`plan.md` breakdown is a good next step, and the `handoff.md` refresh is much
more accurate than the prior snapshot, with a few small factual drifts.

## What landed since `62c0b1c`

- Recovery-loop fixes: rest-first `NeedsRecoverySkill`, macro-level cooldown
  handling, `goto` exhaustion/MV aborts, locked-edge recording, revised
  sleep/wake thresholds (`cee351e`), plus `goto` hint enforcement and
  West Gate–Plains oscillation prevention (`0136096`, `f823163`).
- Duplicate forest-room self-loop recording (`43f338b`) and role-alias
  collision hardening in `get_mob_role()` (`829d90b`).
- Unknown-NPC keyword parsing improvements and tighter `apfel` prompt/guardrails
  (`f9653e9`, `0ba8cd2`, `909e543`).
- Opt-in stall-triggered `advisor.py` POC, disabled by default (`5c85e6c`,
  `fdb9592`); `mud_agent.py` synced with `autopilot()`.
- Ontology groundwork: `edge_meta` (`requires` / `locked` / `last_verified`),
  300s lock TTL, `_satisfied_edge_reqs()`, inventory edge requirements, and
  `revisit_ratio` telemetry surfaced in `dashboard.py` (`b3fdd8c`, `dc6cc70`).
- `teleporter_pickup` recipe `forbids_attr` guard (`bda7134`).

## What is working well

- **Coverage is real**: 109 tests pass, including regression tests for the
  new guards, duplicate-room moves, role collisions, and lock TTL behavior.
- **Live result improved**: latest recorded 60-turn run (`08:18–08:25`,
  version `f823163`) produced `+1216 XP`, `+50 gold`, 1 kill, 2 new rooms
  (`504 → 506` in summaries; `506` room keys in `memory_agy.json`), 11 unique
  rooms, `83.3%` revisit. Previous 60-turn runs were stuck at `0 XP` with
  `97–98%` revisit.
- **Plan breakdown matches the real problem**: the four ontology tasks are
  small, concrete competency questions rather than a speculative world-model
  rewrite, which is the right way to contain policy special-case creep.
- **Advisor is honestly scoped**: opt-in POC behind `--advisor`, not silently
  modifying MCP behavior.
- **Handoff refresh**: test count (`109/109`), eval size (`13` cases,
  `10/13` vs `5/13`), disabled advisor, teleporter ownership, and commit list
  are now consistent with the repo.

## Status of findings from my previous review

| # | Finding | Status |
| --- | --- | --- |
| 1 | `recover` is not in the deterministic guardrail set | **Still open** |
| 2 | Lock TTL conflicts with permanent `failed`-edge blacklisting | **Still open** |
| 3 | `edge_meta` requirement matching is coarse | **Partly addressed** (plan task #1, code unchanged) |
| 4 | Live validation lags HEAD | **Still open** |
| 5 | Docs are stale | **Mostly addressed**; minor drift remains |
| 6 | Advisor not reachable from MCP / POC gaps | **Still open** (acknowledged disabled) |

### 1. [High] `recover` still isn't a guardrail

`agent-py/mud_lib/session.py:916-918` and `agent-py/mud_agent.py:142-144`
force only `flee/wake/stand/recall/open/goto/consider` and sleeping
`wait/score`; `recover` is absent. In the `08:18` live run steps 3–10, `HINT`
repeated `Low stamina -> use 'recover'`, the model sent `e` until `0V`, and
then got `You are too exhausted.` four times, burning about eight turns before
regen allowed movement. Since `recover` is deterministic rest/needs navigation,
it should be in the guardrail set in both paths (with a test).

### 2. [High] Lock TTL vs. failed-edge blacklisting

`_mark_blocked_step()` (`session.py:722`) calls both `record_failure()` and
`record_edge_meta(..., locked=True)`. `_blocked_directions()`
(`memory.py:388`) starts from `_failed_directions(info)`, so once an edge is
marked failed, the 300s lock TTL expiring does not unblock it, and acquiring a
key does not clear it either. The TTL unit test only calls
`record_edge_meta()` without `record_failure()`, so it misses the real path.
This should be resolved before building `blocks`/`unlocks` on top of it:
have one authoritative notion of edge usability, or clear `failed` when a
lock/key status changes.

### 3. [Medium] Coarse `edge_meta` requirement matching

`_satisfied_edge_reqs()` (`session.py:661-670`) treats any bag item containing
`"key"` as satisfying every `requires="key"` edge, and everything derives from
`bag_items`, which is populated only from inventory text and may go stale after
loot/drop/eat/sell. Plan task #1 (obstacle/key mapping) is the right place to
fix this, but matching should use the specific key/obstacle names and refresh
from inventory changes rather than assuming "contains key".

### 4. [Medium] Live validation lags HEAD

`runs/live.log` records version `f823163`; `909e543` (block `attack` verb)
and `dc6cc70` (inventory edge requirements, lock TTL, `revisit_ratio`) have
not been live-validated. The `08:18` run still shows `attack squirrel` producing
`Huh!?!` at step 17 — exactly what `909e543` addresses. Restart the MCP server
and run a fresh 60-turn check on HEAD after the next code fix.

### 5. [Low] Remaining doc drift

- `docs/plan.md:31` Done bullet still says the eval has `18` cases; the repo
  currently has 13 (`5` hint + `8` judgment).
- `docs/handoff.md` reports `504` rooms and `36,023 XP`, while
  `agent-py/memory_agy.json` currently has `506` room keys and the last run
  log shows `37,239 XP` / `271 gold`. Snapshot numbers should be dated or
  generated from memory/summaries.
- `docs/handoff.md:10` says `mud_autopilot` exposes `enable_advisor: false`,
  but `agent-py/mud_mcp.py` neither declares `enable_advisor` in the tool
  schema nor passes it in `handle_tool_call()`. Either expose it explicitly
  or remove the claim.
- `docs/handoff.md` header says HEAD `dc6cc70`; the tree is at `1040b83`
  (the docs commit itself), which is expected but worth keeping consistent.

### 6. [Low] Advisor POC gaps

`MudSession.autopilot()` accepts `enable_advisor`, but MCP cannot reach it.
Internally, `advisor.py` calls `find_path()` without `satisfied_reqs`, and
formats `killer_hint` into the prompt without sanitizing. Acceptable while
disabled by default, but clean these up before enabling it.

## Assessment of the new `plan.md` ontology tasks

1. **Obstacle/key `blocks` & `unlocks` mapping** — good next task, especially
   if it also fixes finding #2 (single source of truth for failed vs locked
   edges) and uses specific key/obstacle matching rather than substring "key".
2. **Structured `contains` tracking for room & corpse items** — worthwhile;
   ensure state is cleared on room change, loot, `sac`, and corpse decay, with
   replay tests for stale `get`/`sac` hints.
3. **Ghost-exit & edge-fidelity telemetry** — cheap, useful counterweight to
   `revisit_ratio`; note it measures invalid exits, not duplicate room-key
   collisions. Keep the duplicate forest-room key watchout in `handoff.md`
   unless a room-fingerprint fix is also planned.
4. **Virtual `teleport <zone>` edges in `find_path()`** — makes sense now that
   Agy carries the teleporter, but gate strictly on `has_teleporter` and safe
   state (not in combat / needing recovery), verify actual command syntax and
   zone naming, and prefer walking paths unless teleportation is needed so
   `goto` MV/rest behavior does not regress.

## Suggested sequence

1. Add `recover` to the deterministic guardrail set in both `session.py` and
   `mud_agent.py`, with tests covering low-stamina and low-HP hints.
2. Reconcile `failed` vs `edge_meta` lock/key state so TTL expiry and key
   acquisition can reopen edges; extend the TTL test to exercise the real
   `_mark_blocked_step()` path.
3. Restart the MCP server and run one fresh 60-turn live validation at HEAD;
   confirm `attack`/`recover` guards and `revisit_ratio`.
4. Fix the remaining doc drift (`13`-case Done bullet, room/XP snapshot, MCP
   `enable_advisor` claim) and restore the duplicate-room-key watchout if it
   is still open.
5. Implement ontology tasks in order: #3 telemetry first (cheap feedback),
   then #1 blocks/unlocks (with #2), then #2 structured `contains`, then #4
   virtual `teleport` edges.
