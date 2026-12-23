# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64, pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path`, `mob_consider` + NPC `role`/`alignment`, `mob_yield`, `zone_cards`, `snippets`, `deaths`), `llm.py` (`ask_apfel_cli`, `classify_npc_role_apfel`, `ask_openai` with Ollama `/api/chat` `think=false`, `sanitize_for_apfel`), `skills.py` (`SkillRegistry` + `agent-py/skills/*.json` recipes including `east_gate_closed.json` + `propose_skills.py` synthesis/gating), `policy.py` (hot-reloaded hints, ANSI mob/object classification, guard/vendor/peaceful-NPC protection, severe-hit & `40% max_hp` flee, `kick` → `wait` pacing, town-to-zone hunt hint, `DEFAULT_PERSONALITY` without `thirst>hunger` bait), and `session.py` (`MudSession`, JSONL/log rotation, `mv <= 10` rest threshold, death telemetry, `consider`/sleeping/`flee` guardrails).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json` + `agent-py/apfel_npc_role_schema.json`)**: Thin `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`) and size-rotated per-step traces to `agent-py/runs/gameplay.jsonl`, with mtime-based hot reload for `mud_lib/llm.py`, `mud_lib/skills.py`, `agent-py/skills/*.json`, and `mud_lib/policy.py`.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`, kickoff `score` + `inventory`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst, any-edible-item hunger, & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, dashboard override queue), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log` + manual override bar, sortable `Monsters`, `Score` (including `Recent Deaths` and `Recent Runs` from `summaries.jsonl`), `Equipment`, and `Inventory` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and size-rotated `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`, `death`, `xp_per_min`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`82/82` passing, including `socketpair` replay tests) and `agent-py/eval_apfel.py` (18-case eval: 12 hint + 6 no-`HINT` judgment cases; `Apfel: 15/18` vs `Baseline: 12/18`).
- **Character Progress (`Agy` — snapshot as of 2026-12-23; live state in `agent-py/memory_agy.json` and `agent-py/runs/summaries.jsonl`)**: **Level 7** (`Agy the Veteran`, `90/90 HP`, `100M`, `2/95 MV`, **`a long sword`** wielded, lit `a lantern`, `139g` on hand + `362g` banked, **`495` rooms** mapped, sleeping in `A Shaded Path Through The Forest`).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.

## Next Steps
See the single active TODO list in [`plan.md`](plan.md).
