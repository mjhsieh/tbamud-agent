# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Python Agent (`agent-py/mud_agent.py`)**: Stdlib-only harness supporting both `apfel --serve` (`apple-foundationmodel`) and remote/local OpenAI-compatible endpoints (`--api-url`, `--model`, `--api-key`).
  - Features: Telnet/ANSI stripping, deterministic login/respawn, hybrid navigation (`--no-hybrid` to disable), `MemoryStore` (`rooms` keyed by `title | first_desc [exits]` with auto-pruned asymmetric reverse edges, BFS `next_step_to_unexplored` & `find_path`, `mob_xp` / `zero_xp_mobs`, `--memory-ttl` expiration + reinforcement), `open door <dir>` handling, combat detection (`is_in_combat`), and episode telemetry in `agent-py/runs/summaries.jsonl`.
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server reusing `TelnetClient` + `MemoryStore`, appending a live transcript to `agent-py/runs/live.log` (`tail -f`).
  - Tools: `mud_connect` (restricted to `REPO_ROOT`), `mud_act` (supports `wait`, `goto <room>`, `recover`), `mud_map`, `mud_autopilot` (delegates N turns to local `apfel --schema --permissive` CLI with `stdin=DEVNULL`, `thirst > hunger > coins` personality, `LAST_CMD`, `IN_COMBAT`, `Needs`, `SKIP_MOBS`, `SAFE_MOB_HINT`, `LOOT_HINT`), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **Character Progress (`Agy`)**: Level 3 (`Agy the Sentry`, `4317` exp, `285` gold, `73` rooms in `agent-py/memory_agy.json`, `kick` learned).
- **Runtime**: Python only. The original Swift `agent/` harness was retired on 2026-12-17 (ADR-003); `agent-py/` + `apfel` is the sole agent runtime.

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) struggle with open-ended MUD spatial reasoning, parameter schemas, and common-sense implications (`It is pitch black`, low HP `BLEEDING`, bare-handed combat).
- Heavy Python reflexes prop up small models but interfere with capable thinking models. A thin **MCP server** (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot`, `mud_disconnect`) + `live.log` side-pane (`tail -f`) lets frontier models (`agy`, Gemini CLI, Claude) play directly with full agency while delegating/testing tactical sub-loops with `apfel --schema`.
- **Prompt & MCP design lessons**: Keep MCP schemas minimal for ~3B models; pass `stdin=subprocess.DEVNULL` when spawning CLI tools from a `stdio` MCP server; disambiguate room keys with the first description line; prune asymmetric reverse edges (`d` → `n` at Temple Square).

## Next Session Goals
1. Review `agent-py/mud_mcp.py` and `agent-py/mud_agent.py` (architecture, edge cases, test coverage).
2. Tackle remaining P1/P2 items in `docs/plan.md`: low-HP/stamina recovery (`rest`/`sleep`), `--policy random | script` regression baselines, or `teleporter` / `help zones` automation.
3. In-game: practice Level 3 skills at Guild of Swordsmen and push **Agy** to Level 4 to explore `The Alchemist's Room (d)`.
