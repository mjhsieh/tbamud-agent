# Deep Review — 2026-12-17 (Claude Code / deepseek-v4.1-flash-cc)

Full read of `agent-py/` (≈1,800 lines), `server/`, and `docs/`, plus a live run of
`python3 -m unittest test_mud_harness` (14 tests, OK) and
`python3 eval_apfel.py --baseline-only` (12/12).

## Verdict

The project is in good shape: clear layering, honest docs, real telemetry, and the
follow-through on `docs/review.md` is unusually good. The main problems are
*convergence* problems — the codebase grew a second decision engine — plus one
strategic question the eval cannot yet answer.

## What is working

- **Layer separation**: `mud_lib/` (telnet, parser, memory) → `MudSession` → MCP
  transport. Each layer has one job.
- **Memory design grounded in play**: room-key disambiguation, asymmetric edge
  pruning, TTL, and consider ratings re-checked after level-up
  (`agent-py/mud_lib/memory.py:151`).
- **Telemetry and offline eval**: `runs/summaries.jsonl` makes regressions visible;
  `eval_apfel.py` runs without a server.
- **Docs as a design journal**: `review.md` → `plan.md` checkoffs → `learnings.md`.
  Most findings from the earlier review were actually fixed.
- **Constraints respected**: stdlib-only, deterministic login, passwords masked in
  logs (`agent-py/mud_lib/telnet.py:134`).

## Findings

### 1. [High] Two divergent decision engines

`agent-py/mud_agent.py` is not a thin frontend over `MudSession`; it is an
independent agent (`grep MudSession mud_agent.py` → 0 references). Consequences:

- The CLI has no needs, light, position, or zone tracking (grep `hungry|thirsty`
  in `mud_agent.py` → 0), while the MCP path has all of them.
- The CLI still carries hardcoded world knowledge the MCP path deliberately
  removed — `PREFERRED_EXPLORE` at `mud_agent.py:35`.
- Door handling exists in 10 places across the two files, with different rules.
- Fixes must be implemented twice, or silently apply to only one path. This is the
  same drift that made the retired Swift harness rot.

**Fix**: make `mud_agent.py` a thin runner over `MudSession` (or delete it and put
its `--policy` modes behind a CLI frontend that owns one loop). One decision path.

### 2. [Medium] Dead and half-wired code

- `MudSession._combat_hints` (`agent-py/mud_mcp.py:448`, 26 lines) is defined and
  never called.
- `MemoryStore.recommend_zone` (`agent-py/mud_lib/memory.py:171`) is referenced
  only by tests. `help zones` output is parsed and stored, but no hint recommends
  a zone — so the plan item "teleporter / `help zones`" is only half done.

**Fix**: delete `_combat_hints`; either surface `recommend_zone` through
`_prioritized_hint` or drop it and correct `docs/plan.md`.

### 3. [Medium] `mud_connect` password default is a login trap

`MudSession.connect` defaults the password to `pass1234`
(`agent-py/mud_mcp.py:251`), while CLI characters use `botpass1`, and `password`
is not in the tool schema (`agent-py/mud_mcp.py:54`). Calling
`mud_connect {"name": "Echo"}` retries the login loop for up to ~100 seconds and
fails with an unhelpful error.

**Fix**: expose an optional `password` (only when needed) or persist the password
in the character's memory file.

### 4. [Medium] `goto` still acts before it knows it can succeed

`agent-py/mud_mcp.py:375` sends `recall` whenever the target exists somewhere in
memory but has no current path. The character moves as a side effect of a failed
path query, then `goto` may still report failure. This is the leftover half of
bug 5 from `docs/review.md`. Also, substring matching makes `goto "Temple"` while
standing in Temple Square report "Already at Temple Square".

**Fix**: only recall when a path from the recall destination exists; match room
titles more strictly (e.g. normalized title or explicit room key).

### 5. [Medium] Failed exits leak into "Unexplored"

`_build_apfel_prompt` (`agent-py/mud_mcp.py:559`) and `_format_turn_result`
(`agent-py/mud_mcp.py:654`) compute `unexplored` without excluding `failed`, while
`next_step_to_unexplored` and `choose_navigation_step` do exclude them. The model
can receive `AVOID: e` and `HINT: Explore exit -> use 'e'` in the same prompt.

**Fix**: filter `failed` in both places (one line each).

### 6. [Low] Hunger can clear incorrectly

`_sync_needs_from_text` (`agent-py/mud_mcp.py:214`) sets `hungry = False` on any
`"You eat "`, even when the food was insufficient. tbaMUD only confirms with
`"You are full."` (or re-reports hunger). The state then mislabels `Needs` until
the next hunger tick.

**Fix**: clear hunger only on `"You are full."` / `"You are no longer hungry."`.

### 7. [Low] Telnet parser drops a split `IAC`

`strip_telnet_iac` (`agent-py/mud_lib/telnet.py:26`) drops a trailing `0xFF` when a
recv boundary splits an `IAC` sequence, then emits the next command byte as game
text. Rare on localhost, but this is the layer everything depends on.

**Fix**: keep a `pending_iac` flag in the existing `state` dict; add a replay test.

### 8. [Low] `mud_autopilot` can outlive the client

Worst case 15 turns × (30 s apfel timeout + up to 4.5 s read) ≈ 8 minutes; the
default 5 turns ≈ 3 minutes. Most MCP clients time out well before that.

**Fix**: lower the default turn cap and/or the apfel timeout, or document autopilot
as a long-running call.

## Strategic question: what the eval actually measures

Every case in `eval_apfel.py` embeds the exact `HINT` line the harness generates,
so the eval measures "can the model copy the hinted command." Result:
baseline 12/12, apfel 11/12 — the deterministic decision table already answers
everything the model is given. The harness is carrying `apfel`, not the reverse.

The project has effectively converged on its strongest form: **a competent
reflex harness exposed as MCP tools for a frontier model**, with `apfel` as a
cheap tactical executor. To learn whether the on-device model adds judgment, run
a *blind* eval — the same states with `HINT` / `SKIP_MOBS` / `AVOID` stripped — and
compare against the scripted policy. If it cannot beat the script there either,
stop investing in it as a planner. Either way, remaining effort belongs in the
MCP path: `goto`/`recover` reliability, memory accuracy, non-blocking autopilot.

## Docs and hygiene

- **No root `README.md`.** Quickstart lives only in `docs/handoff.md`, which still
  names the old workspace path `~/Repos/MUD` (`docs/handoff.md:3`).
  Per the `claude_personal` conventions, operational facts belong in the root
  README/HANDOFF.
- `docs/` predates the `claude_personal` layout: no `docs/README.md` index, no
  `decisions/NNNN-*`, no designs/notes split. There are now three ADRs in one
  `decisions.md`; worth migrating before it grows further.
- `agent-py/runs/live.log` is ~415 KB and unbounded; rotate or truncate.
- Telemetry logs login-failure episodes (`steps_run: 0`, two `LFM` rows) with no
  reason. Add `login_ok` / `error` fields so summaries are usable for comparison.
- Tests cover parsers, memory, and hints, but not the riskiest code:
  `login_tbamud`, the `read_turn` debounce/IAC loop, and multi-step `goto`.
  `live.log` is free fixture data for all three.

## Suggested sequence

1. Collapse to one engine (findings 1 and 5) — everything else gets cheaper.
2. Delete `_combat_hints`, wire or remove `recommend_zone`, fix the `mud_connect`
   password trap (findings 2–3).
3. Add the blind eval — a small change that decides where the next effort goes.
4. Telnet `IAC` fix plus replay tests from `live.log` (findings 7 and test gaps).
5. Root README and docs layout migration.
