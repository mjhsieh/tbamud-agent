# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)
**Last updated**: 2026-12-24 by `opencode` — HEAD `e2ea50c` plus committed room-key collision disambiguation.

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64, pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`). Local tbaMUD source checkout is at `~/Repos/GitHub/tbamud`.
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `parse_room_details` with full normalized-description fingerprint, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path` skipping `failed` & `edge_meta` blocked/expired-lock edges, stale-edge reconciliation via `effective_failed_commands`/`_edge_meta_reopens` with `300s` lock TTL + satisfied `requires`, `resolve_room_key` fingerprint disambiguation preserving collision keys as `... [exits] #<hash>` across reloads, `record_edge_meta`, keyword-alias `get_mob_role`, `mob_consider` + NPC `role`/`alignment`, `mob_yield`, `zone_cards`, `snippets`, `deaths`), `llm.py` (`ask_apfel_cli`, `classify_npc_role_apfel`, `ask_openai` with Ollama `/api/chat` `think=false`, `sanitize_for_apfel`, tightened `APFEL_SYSTEM_PROMPT`), `advisor.py` (stall-triggered advisor POC, currently **disabled by default** via `enable_advisor=False`), `skills.py` (`SkillRegistry` + `RecipeSkill.forbids_attr` + `agent-py/skills/*.json` recipes + `propose_skills.py`), `policy.py` (hot-reloaded hints, Plains west-march hint, ANSI mob/object classification, zone-aware protected NPCs via `_ZONE_PROTECTED_NPCS`/`effective_mob_role`, severe-hit & `40% max_hp` flee, `kick` → `wait` pacing, town-to-zone hunt hint, `guard_invalid_command`, `guard_invalid_move`, `translate_llm_command` (`talk <npc>` → `look <npc>`), known-exit fallback hint, `guard_unneeded_consumption`), and `session.py` (`MudSession`, JSONL/log rotation, `last_room_output` + `ROOM_CONTEXT (unchanged)` prompt context, `mv <= 4` rest threshold + `30s` sleep `wait`, `_satisfied_edge_reqs()`, `goto` MV<=4 alignment, death telemetry, `consider`/sleeping/`flee`/`goto` guardrails).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json` + `agent-py/apfel_npc_role_schema.json`)**: Thin `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`) and size-rotated per-step traces to `agent-py/runs/gameplay.jsonl`, with mtime-based hot reload for `mud_lib/llm.py`, `mud_lib/advisor.py`, `mud_lib/skills.py`, `agent-py/skills/*.json`, and `mud_lib/policy.py` only.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`, kickoff `score` + `inventory`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst, any-edible-item hunger, & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, `enable_advisor: false`, dashboard override queue), and `mud_disconnect`.
  - Registered in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`; also configured for `opencode` in `~/.config/opencode/opencode.json`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log` + manual override bar, sortable `Monsters`, `Score` (including `Recent Deaths` and `Recent Runs` with `XP/min` and `Revisit %` from `summaries.jsonl`), `Equipment`, and `Inventory` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` synchronized with `autopilot()` (`--personality`, `--advisor`, `live.log`, `gameplay.jsonl`, override queue, `goto` guardrail, `revisit_ratio` telemetry in `summaries.jsonl`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (**116/116 passing**) and `agent-py/eval_apfel.py` (13-case eval: 5 hint + 8 no-`HINT` judgment cases; `Apfel: 10/13` vs `Baseline: 5/13`).
- **Character Progress (`Agy` — snapshot from live log/memory on 2026-12-24 14:52)**: **Level 7** (`Agy the Veteran`, `89/90 HP`, `100/100 M`, `39,833 XP`, `220g` on hand, **`522` rooms** mapped), carrying **`the teleporter`** (last recorded).

## Recent Commits (2026-12-24)
- Room-key collision fix — `parse_room_details()` full-description fingerprints + `MemoryStore.resolve_room_key()` (`... [exits] #<hash>` keys), legacy fingerprint adoption, reload filter preserving collision keys, and parser/key/path/reload regressions; live-verified Midgaard `Inside The West Gate` ↔ `The Edge Of The Forest` (`goto` works both ways and survives MCP restart).
- `e2ea50c` — Reconcile stale failed edges with lock TTL and requirements (`effective_failed_commands`, requirement reopening, neighbor retention).
- `9425cf0` — Harden command boundary and preserve room context.
- `d580906` — Fix recovery context and zone-aware mercenary protection.
- `1040b83` — Break down ontology tasks in plan.md and update handoff.md for opencode.
- `dc6cc70` — Wire inventory edge requirements, lock TTL expiration, and `revisit_ratio` in dashboard.
- `909e543` — Block unsupported `attack` verb in `guard_invalid_command`.
- `f823163` — Align `goto` MV threshold (`<= 4`) with rest check and march west across Plains.

## Known Issues / Watchouts
- **Hot reload scope**: `_reload_if_changed()` only reloads `llm`, `advisor`, `skills`, `skills/*.json`, and `policy`. After editing `session.py`, `memory.py`, or `mud_mcp.py`, restart the MCP server (kill the `mud_mcp.py` child process; `opencode` respawns it on the next tool call).
- **Apple FoundationModels safety guardrails**: Avoid words like `kill`, `attack`, or `target` in `APFEL_SYSTEM_PROMPT` (`llm.py`), as they can trip `[guardrail]` errors on `apfel`. Prefer deterministic Python guards in `policy.py` (`guard_invalid_command`).
- **Mid-combat turn boundary**: a 15-turn `mud_autopilot` call can end mid-combat; reconnecting and issuing `flee` before `mud_disconnect` avoids leaving the character in a fight.
- **Stale `failed` vs `edge_meta` lock TTL**: fixed in `e2ea50c`; `effective_failed_commands()` and `_blocked_directions()` now reopen expired locks/requirements while retaining non-movement failures. Regression tests cover the real `_mark_blocked_step()` path and requirement release.
- **Room-key collision keys and reload filters**: collision suffixes live after the exits bracket (`... [e,w] #<8hex>`); any key-filtering/migration code must use `_key_has_exits_suffix()` (or equivalent) rather than `key.endswith("]")`, or reloads drop colliding rooms again.
- **Fallback hint is only local**: with no unexplored exit or reachable path target, `Leave room -> use '<dir>'` can oscillate between adjacent rooms; it needs a town-exit/hunting-zone goal to break the loop.

## Message for `opencode`
Hi `opencode` — stale-edge reconciliation (`e2ea50c`), command-boundary/context hardening (`9425cf0`), and room-key collision disambiguation are committed and live-verified; `Inside The West Gate Of Midgaard` ↔ `The Edge Of The Forest` now routes via `goto` both ways and survives an MCP restart (116/116 tests). Remember `docs/plan.md` is still the single active TODO list and its stale-edge/room-key items may not yet be checked off. Filter any new room-key migration with `_key_has_exits_suffix()` so ` #hash` collision keys survive reloads. Good luck pushing Agy to Level 8!

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.
- Prompt-level instructions do not reliably stop small-model command hallucinations; keep deterministic command guards (`guard_invalid_command`, `guard_teleporter_command`, `guard_unneeded_consumption`) in front of every LLM action, and never snapshot a hot-reloadable default into long-lived session state.

## Next Steps
See the single active TODO list in [`plan.md`](plan.md).
