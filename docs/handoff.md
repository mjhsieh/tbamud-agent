# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore` with `title | first_desc [exits]` keys, asymmetric reverse-edge pruning, `unexplored_exits`, `find_path`, `mob_consider` level-aware safety, `mob_yield`, `recommend_zone`).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a live transcript to `agent-py/runs/live.log` (`tail -f`).
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password`), `mud_act` (supports `wait`, `goto <room>`, `recover`), `mud_map`, `mud_autopilot` (delegates N turns to local `apfel --schema --permissive` CLI with `stdin=DEVNULL`, `thought`-first schema, 3-rule `HINT` prompt, `thirst > hunger > coins` personality, `Needs`, `SKIP_MOBS`), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`24/24` passing) and `agent-py/eval_apfel.py` (12-case eval with `--baseline-only`, `--blind`, and `--api-url`).
- **Character Progress (`Agy`)**: Level 4 (`Agy the Fighter`, `8186` exp, `512` gold, `119` rooms in `agent-py/memory_agy.json`, `kick` fair, `autodoor`/`autokey`/`autoloot`/`autogold` enabled, `canteen` + `teleporter` + `torch` in bag).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops.
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.

## Next Session Goals
1. **[HIGH PRIORITY TODO]** Fix `recover()` in `agent-py/mud_mcp.py` so it verifies arrival at `"The Bakery"`, `"Temple Square"`, or `"General Store"` (via `self.current_room`) before issuing `buy 2 danish` / `drink fountain` / `buy torch`, and checks actual food in bag instead of only `"eat danish"`.
2. Explore Level 4+ areas with **Agy** (`The Alchemist's Room (d)` in the Newbie Zone, `Miden'Nir` `4-10`, or `River Island Of Minos` `4-25`).
2. Add replay tests for `login_tbamud`, `read_turn` debounce, and `live.log` rotation if `live.log` grows too large.
3. Optional: add a root `README.md` and migrate `docs/` layout per `docs/README.md`.
