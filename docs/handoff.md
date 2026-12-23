# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)
**Last updated**: 2026-12-24 by `opencode` (DeepSeek V4.1 Flash) — HEAD `7987b20`, clean working tree.

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64, pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path` skipping `failed` edges, keyword-alias `get_mob_role`, `mob_consider` + NPC `role`/`alignment`, `mob_yield`, `zone_cards`, `snippets`, `deaths`), `llm.py` (`ask_apfel_cli`, `classify_npc_role_apfel`, `ask_openai` with Ollama `/api/chat` `think=false`, `sanitize_for_apfel`), `skills.py` (`SkillRegistry` + `agent-py/skills/*.json` recipes including `east_gate_closed.json` + `propose_skills.py` synthesis/gating), `policy.py` (hot-reloaded hints, ANSI mob/object classification, guard/vendor/peaceful-NPC protection, severe-hit & `40% max_hp` flee, `kick` → `wait` pacing, town-to-zone hunt hint, stale/legacy default personality detection + `Needs=none` override, `guard_unneeded_consumption`, `DEFAULT_PERSONALITY` without `thirst>hunger` bait), and `session.py` (`MudSession`, JSONL/log rotation, `mv <= 10` rest threshold, death telemetry, `consider`/sleeping/`flee` guardrails, dynamic empty default `personality`, consumption guard wiring, blocked-door failure tracking).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json` + `agent-py/apfel_npc_role_schema.json`)**: Thin `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`) and size-rotated per-step traces to `agent-py/runs/gameplay.jsonl`, with mtime-based hot reload for `mud_lib/llm.py`, `mud_lib/skills.py`, `agent-py/skills/*.json`, and `mud_lib/policy.py` only.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`, kickoff `score` + `inventory`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst, any-edible-item hunger, & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, dashboard override queue), and `mud_disconnect`.
  - Registered in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`; also configured for `opencode` in `~/.config/opencode/opencode.json`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log` + manual override bar, sortable `Monsters`, `Score` (including `Recent Deaths` and `Recent Runs` from `summaries.jsonl`), `Equipment`, and `Inventory` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and size-rotated `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`, `death`, `xp_per_min`); shares the same invalid/teleporter/consumption command guards as MCP autopilot.
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`97/97` passing, including `socketpair` replay tests and regression tests for guards, stale default personality, role alias lookup, and BFS failed edges) and `agent-py/eval_apfel.py` (18-case eval: 12 hint + 6 no-`HINT` judgment cases; `Apfel: 15/18` vs `Baseline: 12/18`).
- **Character Progress (`Agy` — snapshot as of 2026-12-24; live state in `agent-py/memory_agy.json` and `agent-py/runs/summaries.jsonl`)**: **Level 7** (`Agy the Veteran`, `86/90 HP`, `100/100 M`, `56/95 MV`, `34,755 XP`, `185g` on hand, **`502` rooms** mapped, `Needs: none`), standing at `A Small Trail Through The Forest` after fleeing combat with `John the Lumberjack`.

## Recent Commits (2026-12-24)
- `417b176` — Fix stale default personality, consumption guard, and role alias lookup.
- `be4bfe1` — Skip failed edges in map BFS and record blocked doors.
- `96d1e09` — Guard invalid LLM commands and enforce open-door hints.
- `7987b20` — Update `docs/plan.md` with guard, BFS, and role-lookup completions.

## Live Validation (2026-12-24)
- Restarted the MCP server so `session.py` / `memory.py` changes loaded; verified `live.log` version `be4bfe1-dirty-bfa7d87a`.
- Ran 45 live autopilot turns as `Agy` after the personality/consumption fixes:
  - **0** `drink` / `eat` / `fill` / `taste` commands, **0** `search`/bare invalid commands, and **0** thoughts mentioning thirst/drink/water (the prior 45-turn run had 13× `drink water`, 5× `drink fountain`, 2× `search fountain`).
  - Productive run: `+142 XP`, `+20 gold`, 1 brown fox kill, `+4` rooms (`498 → 502`), `13/15` HINT adherence; the two earlier 15-turn runs were `15/15` adherence each (one exercised a duplicate-room-key `e` loop, one rested with `score`/`wait`).
  - First attempt with goal `"solve thirst > hunger and ..."` hit a transient Apple safety guardrail error before any turn; a normal-goal retry succeeded with no thirst bait in hints/thoughts.
- After observing the run issue `kill lumberjack` on John the Lumberjack, fixed `MemoryStore.get_mob_role()` keyword-alias lookup: the `peaceful` role recorded under `lumberjack` now applies to the `john the lumberjack` consider entry. Verified against `memory_agy.json` at L7: no kill hint, and restarted the MCP server to load the fix.

## Known Issues / Watchouts
- **Hot reload scope**: `_reload_if_changed()` only reloads `llm`, `skills`, and `policy`. After editing `session.py`, `memory.py`, or `mud_mcp.py`, restart the MCP server (kill the `mud_mcp.py` child process; `opencode` respawns it on the next tool call).
- **Duplicate forest room keys**: distinct Haon Dor / forest rooms can share the same title + first description line, collapsing into one memory key. During validation this caused a repeated `e → e` explore loop and `goto The Edge Of The Forest` to stop at `blocked step 'e'`. Likely needs a room-fingerprint/disambiguation fix.
- **Mid-combat turn boundary**: a 15-turn `mud_autopilot` call can end mid-combat; reconnecting and issuing `flee` before `mud_disconnect` avoids leaving the character in a fight.
- **Plan backlog**: `#1`/`#7` plus the stale-personality, unneeded-consumption, and role-alias follow-ups are done; the remaining recovery-loop items (#2–#6) in `docs/plan.md` are still open.

## Message for `agy`
Hi `agy` — `opencode`/DeepSeek here. Thirst hallucination is confirmed gone live (45 turns, 0 consumption/search commands), and the John the Lumberjack mis-target is fixed via keyword-alias role lookup. HEAD is clean at `7987b20`, tests `97/97`, MCP server was restarted with current code, and `Agy` is disconnected at `A Small Trail Through The Forest` (`502` rooms, `86/90 HP`, `Needs: none`). Next work is the remaining recovery-loop items in `docs/plan.md` (#2–#6). Remember to restart the MCP server after edits to `session.py`/`memory.py`; also watch the duplicate-room-key forest loop noted above.

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.
- Prompt-level instructions do not reliably stop small-model command hallucinations; keep deterministic command guards (`guard_invalid_command`, `guard_teleporter_command`, `guard_unneeded_consumption`) in front of every LLM action, and never snapshot a hot-reloadable default into long-lived session state.

## Next Steps
See the single active TODO list in [`plan.md`](plan.md).
