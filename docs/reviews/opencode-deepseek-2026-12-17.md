# Deep Review — 2026-12-17 (OpenCode / DeepSeek V4.1 Flash)

Full read of `agent-py/` (~1,800 lines), `server/`, and `docs/`, plus a run of
`python3 -m unittest discover -s agent-py -p 'test_*.py'` (19 tests, OK) and
`python3 eval_apfel.py --baseline-only` (12/12).

## Verdict

The project is in good shape: clean layering, honest docs, real telemetry, and
the previous review's findings were mostly fixed. `mud_agent.py` is now a thin
runner over `MudSession`, `_combat_hints` is gone, failed exits are excluded
from "Unexplored", login fails fast, telnet split-`IAC` handling is fixed, and
a `--blind` eval exists. Remaining issues are mostly edge-case correctness and
doc drift.

## What is working

- **Layer separation**: `mud_lib/` (telnet, parser, memory) → `MudSession` →
  MCP stdio transport / CLI runner. Each layer has one job, and both frontends
  share one decision engine.
- **Memory grounded in play**: room-key disambiguation (`title | first_desc
  [exits]`), asymmetric-edge pruning, TTL with reinforcement, consider ratings
  re-checked after level-up, and mob XP/yield tracking.
- **Robustness**: `REPO_ROOT` guard on `mud_connect`, password masking in logs,
  `stdin=DEVNULL` for the apfel subprocess, respawn handling, door auto-open.
- **Repo hygiene**: `memory_*.json` and `runs/` are gitignored (not tracked),
  and the ADR / plan / learnings docs are unusually disciplined.

## Findings

### 1. [Medium] Hunger still clears on any `"You eat "`

`agent-py/mud_mcp.py:217` sets `hungry = False` on any `"You eat "` line.
Finding 6 from `docs/claude-deepseek-review.md` was not fully fixed; the added
test (`test_hunger_remains_when_eat_followed_by_hungry`) passes only because
its fixture re-sends `"You are hungry."`. After eating something insufficient,
`Needs` reports `none` until the next hunger tick.

**Fix**: clear hunger only on `"You are full."` / `"You are no longer hungry."`.
Adjust the test fixture to assert that case directly.

### 2. [Medium] Closed doors in `goto` don't stop or get recorded

`goto` (`agent-py/mud_mcp.py:391-393`) retries once with `open door <dir>`, but
`FAILURE_MARKERS` (`agent-py/mud_mcp.py:41-52`) contains `"The grate seems to be
closed"` and not `"The door seems to be closed."`. If the open or the retry
fails, the failure loop never triggers, so `goto` keeps stepping and never
records the blocked exit — unlike `auto_open_door_if_closed`.

**Fix**: add the marker to `FAILURE_MARKERS` and/or reuse
`auto_open_door_if_closed`'s open/verify/record logic inside `goto`.

### 3. [Low] `light_out` clears on any `"you hold "`

`_sync_light_from_text` (`agent-py/mud_mcp.py:190-195`) clears `light_out` on
`"you hold "` (e.g. `"You hold a sword"`) and on any `parse_room` hit. A
pitch-black message could therefore be cleared by unrelated output.

**Fix**: match only explicit light messages (`"you light "`, `"you now have a
light source"`, etc.); drop the generic `"you hold "` and room-block resort.

### 4. [Low] `find_path` matches substrings anywhere

`MemoryStore.find_path` (`agent-py/mud_lib/memory.py:235`) checks
`needle in start_room.lower()`, so `goto "Temple"` while standing in
`Temple Square | ...` reports `Already at Temple Square`. Substring matching
also makes short queries ambiguous.

**Fix**: prefer exact normalized-title matches, then fall back to substring
matching on the title portion (or accept explicit room keys).

### 5. [Low] `_needs_rest` under-detects low HP from prompts

Prompt stats (`10H 100M 12V`) have no `max_hp`, so `_needs_rest`
(`agent-py/mud_mcp.py:206-213`) falls back to `hp <= 14`. A 50-HP character at
20 HP won't rest until they run `score` again.

**Fix**: cache `max_hp`/`max_mv` on `MudSession` when a `score` block is parsed
and reuse them in `_needs_rest` and `_build_apfel_prompt`.

### 6. [Low] Unknown-NPC keyword extraction can fire on items

`_unknown_npc_keyword` (`agent-py/mud_mcp.py:453-474`) denies a fixed set of
scenery words, then treats any remaining post-exit line as an NPC subject and
picks its last word. `"A small dagger is lying here."` becomes
`consider dagger` and can loop. Generic item/room-description lines are not
filtered.

**Fix**: match known mob-line verbs (`stands|sits|is ... here`), skip lines
about items on the floor, and prefer the full subject keyword span over the
last word.

### 7. [Low] Kill result overwrites an unsafe consider rating

On a kill with XP > 1, `act` (`agent-py/mud_mcp.py:352-353`) records
`"The perfect match!"` for the mob regardless of its prior rating. A lucky win
against a previously unsafe mob can become a default "safe XP target" hint.

**Fix**: only upgrade an unknown rating, or keep an unsafe rating at the same
character level.

### 8. [Low] `--blind` eval leaks `SKIP_MOBS` and `AVOID`

`eval_apfel.py:226-227` strips only `HINT:` lines. `SKIP_MOBS (0 XP): ...` and
`AVOID: ...` remain in the prompt, so "blind" still hands the model curated
mob/command exclusions.

**Fix**: strip `SKIP_MOBS` and `AVOID` lines as well (or document that blind
means "hint only removed").

### 9. [Low] Dead and duplicated code

- `MemoryStore.recommend_zone` (`agent-py/mud_lib/memory.py:171`) is referenced
  only by tests; `docs/plan.md` marks the `help zones` / teleporter item
  complete even though no hint recommends a zone.
- `ask_openai` (`agent-py/mud_agent.py:33`) and `ask_openai_compat`
  (`agent-py/eval_apfel.py:172`) duplicate the same schema/prompt/response
  parsing and have already drifted (`max_tokens`, error handling).

**Fix**: surface `recommend_zone` in `_prioritized_hint`/`mud_map` or drop it
and correct the plan; extract the OpenAI-compatible call into one shared
helper.

### 10. [Low] Operational and doc drift

- `docs/handoff.md` still names `~/Repos/MUD` and removed features
  (`--no-hybrid`, `SAFE_MOB_HINT`, `LOOT_HINT`, `LAST_CMD`).
- No root `README.md`; `docs/README.md` and
  `docs/claude-deepseek-review.md` are untracked.
- `agent-py/runs/live.log` is ~500 KB and unbounded.
- `mud_autopilot` can still run for minutes (15 turns × 30 s apfel timeout plus
  reads); default cap/timeout could be lower or documented as long-running.
- `MudSession.connect` defaults to `pass1234` while the CLI defaults to
  `botpass1`; fail-fast now makes this a clear error, but the defaults still
  disagree.
- Tests still skip the riskiest paths: `login_tbamud`, the `read_turn`
  debounce loop, and multi-step `goto`/door failure. `live.log` is available as
  fixture data.

## Strategic note

The eval measures hint-following: every non-blind case embeds the exact `HINT`
line the harness generates, so the scripted baseline scores 12/12 and the model
is mostly copying a decision table. That is fine as a regression test for the
harness, but it does not measure whether `apfel` adds judgment. After fixing
`--blind` to strip all harness hints, run it once; if the local model does not
beat the script there, keep it as a cheap tactical executor and stop investing
in it as a planner.

Remaining effort belongs in the MCP path: the `goto`/door fix, hunger/light
state accuracy, shared OpenAI helper, missing tests, and docs cleanup.

## Suggested sequence

1. Fix the three gameplay-state bugs (findings 1–3) and `goto` path matching (4).
2. Wire or remove `recommend_zone`; deduplicate the OpenAI helper (finding 9).
3. Fix `--blind` and run it once to settle the apfel question (finding 8).
4. Add tests for `login_tbamud`, `read_turn` debounce, and `goto`/doors (10).
5. Refresh `handoff.md`/`plan.md`, commit untracked docs, add root README, and
   rotate `live.log` (finding 10).
