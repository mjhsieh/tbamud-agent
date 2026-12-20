# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path`, `mob_consider`, `mob_yield`, `recommend_zone`), `llm.py` (`ask_apfel_cli`, `ask_openai`, `sanitize_for_apfel`), `policy.py` (hot-reloaded hints, guard/vendor protection, `sac corpse`, `LAST_ERROR`, rest hysteresis).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`), with mtime-based hot reload for `mud_lib/llm.py` and `mud_lib/policy.py`.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, conditional `PERSONALITY`, `EXITS`/`Food`/`LAST_ERROR` context), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log`, `Monsters`, and `Score` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`40/40` passing) and `agent-py/eval_apfel.py` (12-case eval with `--baseline-only`, `--blind`, and `--api-url`).
- **Character Progress (`Agy`)**: **Level 6** (`Agy the Warrior`, `68/80 HP`, `100M`, `48/94 MV`, `32,469` exp, `294` gold, **`a long sword`** wielded, **`kick (good)`**, `5` practice sessions left, **`208` rooms** mapped in `agent-py/memory_agy.json`, `autodoor`/`autokey`/`autoloot`/`autogold` enabled, at `The Tournament And Practice Yard [d,n]`).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.

## Next Steps
See the single active TODO list in [`plan.md`](plan.md).
