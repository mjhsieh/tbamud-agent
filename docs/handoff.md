# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)
**Last updated**: 2026-12-24 by `opencode` — HEAD `d580906` (plus uncommitted command-boundary/context fixes and docs updates).

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64, pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`). Local tbaMUD source checkout is at `~/Repos/GitHub/tbamud`.
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path` skipping `failed` & `edge_meta` blocked/expired-lock edges, `record_edge_meta`, keyword-alias `get_mob_role`, `mob_consider` + NPC `role`/`alignment`, `mob_yield`, `zone_cards`, `snippets`, `deaths`), `llm.py` (`ask_apfel_cli`, `classify_npc_role_apfel`, `ask_openai` with Ollama `/api/chat` `think=false`, `sanitize_for_apfel`, tightened `APFEL_SYSTEM_PROMPT`), `advisor.py` (stall-triggered advisor POC, currently **disabled by default** via `enable_advisor=False`), `skills.py` (`SkillRegistry` + `RecipeSkill.forbids_attr` + `agent-py/skills/*.json` recipes + `propose_skills.py`), `policy.py` (hot-reloaded hints, Plains west-march hint, ANSI mob/object classification, zone-aware protected NPCs via `_ZONE_PROTECTED_NPCS`/`effective_mob_role`, severe-hit & `40% max_hp` flee, `kick` → `wait` pacing, town-to-zone hunt hint, `guard_invalid_command`, `guard_invalid_move`, `translate_llm_command` (`talk <npc>` → `look <npc>`), known-exit fallback hint, `guard_unneeded_consumption`), and `session.py` (`MudSession`, JSONL/log rotation, `last_room_output` + `ROOM_CONTEXT (unchanged)` prompt context, `mv <= 4` rest threshold + `30s` sleep `wait`, `_satisfied_edge_reqs()`, `goto` MV<=4 alignment, death telemetry, `consider`/sleeping/`flee`/`goto` guardrails).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json` + `agent-py/apfel_npc_role_schema.json`)**: Thin `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`) and size-rotated per-step traces to `agent-py/runs/gameplay.jsonl`, with mtime-based hot reload for `mud_lib/llm.py`, `mud_lib/advisor.py`, `mud_lib/skills.py`, `agent-py/skills/*.json`, and `mud_lib/policy.py` only.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`, kickoff `score` + `inventory`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst, any-edible-item hunger, & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, `enable_advisor: false`, dashboard override queue), and `mud_disconnect`.
  - Registered in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`; also configured for `opencode` in `~/.config/opencode/opencode.json`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log` + manual override bar, sortable `Monsters`, `Score` (including `Recent Deaths` and `Recent Runs` with `XP/min` and `Revisit %` from `summaries.jsonl`), `Equipment`, and `Inventory` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` synchronized with `autopilot()` (`--personality`, `--advisor`, `live.log`, `gameplay.jsonl`, override queue, `goto` guardrail, `revisit_ratio` telemetry in `summaries.jsonl`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (**113/113 passing**) and `agent-py/eval_apfel.py` (13-case eval: 5 hint + 8 no-`HINT` judgment cases; `Apfel: 10/13` vs `Baseline: 5/13`).
- **Character Progress (`Agy` — snapshot as of 2026-12-24)**: **Level 7** (`Agy the Veteran`, `90/90 HP`, `100/100 M`, `36,023 XP`, `221g+` on hand + bank gold, **`504` rooms** mapped), now carrying **`the teleporter`** (picked up from `The Reading Room` west of Temple) and `( 2) a mushroom`.

## Recent Commits (2026-12-24)
- `d580906` — Fix recovery context and zone-aware mercenary protection.
- **Uncommitted (pending review)**: `talk`→`look` translation, invalid-move guard, known-exit fallback hint, `last_room_output` / `ROOM_CONTEXT`, plus ADR-004/005, `design.md`, and test coverage.
- `dc6cc70` — Wire inventory edge requirements, lock TTL expiration, and `revisit_ratio` in dashboard.
- `909e543` — Block unsupported `attack` verb in `guard_invalid_command`.
- `bda7134` — Skip `teleporter_pickup` recipe when already carrying teleporter (`forbids_attr`).
- `f823163` — Align `goto` MV threshold (`<= 4`) with rest check and march west across Plains.
- `0136096` — Enforce `goto` hints and prevent West Gate–Plains oscillation.
- `b3fdd8c` — Add ontology `edge_meta`, `revisit_ratio` telemetry, and plan items.
- `0ba8cd2` — Tighten `apfel` prompt for cityguards and block placeholder targets.
- `fdb9592` — Disable `advisor` by default and sync `mud_agent.py` with `autopilot`.

## Known Issues / Watchouts
- **Hot reload scope**: `_reload_if_changed()` only reloads `llm`, `advisor`, `skills`, `skills/*.json`, and `policy`. After editing `session.py`, `memory.py`, or `mud_mcp.py`, restart the MCP server (kill the `mud_mcp.py` child process; `opencode` respawns it on the next tool call).
- **Apple FoundationModels safety guardrails**: Avoid words like `kill`, `attack`, or `target` in `APFEL_SYSTEM_PROMPT` (`llm.py`), as they can trip `[guardrail]` errors on `apfel`. Prefer deterministic Python guards in `policy.py` (`guard_invalid_command`).
- **Mid-combat turn boundary**: a 15-turn `mud_autopilot` call can end mid-combat; reconnecting and issuing `flee` before `mud_disconnect` avoids leaving the character in a fight.
- **Stale `failed` vs `edge_meta` lock TTL**: `_blocked_directions()` still starts from permanent `failed` directions, so a locked gate recorded by `_mark_blocked_step()` can stay blocked after the 300s lock TTL expires; this is the likely cause of the Midgaard `Inside The West Gate` route disconnect.
- **Fallback hint is only local**: with no unexplored exit or reachable path target, `Leave room -> use '<dir>'` can oscillate between adjacent rooms; it needs a town-exit/hunting-zone goal to break the loop.

## Message for `opencode`
Hi `opencode` — `agy` handing off here. All previous `plan.md` items and watchouts were completed, `Agy` now carries **`the teleporter`** (from `The Reading Room`), `advisor.py` is disabled by default (`enable_advisor=False`), `mud_agent.py` is synced with `autopilot()`, and the West Gate–Plains oscillation + `5V` `goto` deadlock + `attack` verb issues are fixed (`109/109` tests passing). We started the lightweight ontology-backed world model (`edge_meta` with `requires`/`locked`/`last_verified`, `300s` lock TTL, `_satisfied_edge_reqs()`, and `revisit_ratio` in `summaries.jsonl` + `dashboard.py`) and broke the remaining work into 4 small tasks in `docs/plan.md` (especially #4 virtual `teleport <zone>` edges in `find_path()` and #3 `ghost_exits` telemetry). Also note: `tbamud` MCP may need a quick restart if you want it on the latest `session.py`/`memory.py` (`dc6cc70`). Good luck pushing Agy to Level 8!

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.
- Prompt-level instructions do not reliably stop small-model command hallucinations; keep deterministic command guards (`guard_invalid_command`, `guard_teleporter_command`, `guard_unneeded_consumption`) in front of every LLM action, and never snapshot a hot-reloadable default into long-lived session state.

## Next Steps
See the single active TODO list in [`plan.md`](plan.md).
