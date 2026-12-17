# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Python Agent (`agent-py/mud_agent.py`)**: Stdlib-only harness supporting both `apfel --serve` (`apple-foundationmodel`) and remote/local OpenAI-compatible endpoints (`--api-url`, `--model`, `--api-key`).
  - Features: Telnet/ANSI stripping, deterministic login/respawn, hybrid navigation (`--no-hybrid` to disable), `MemoryStore` (`rooms` keyed by `title [exits]`, BFS `next_step_to_unexplored`, `--memory-ttl` expiration + reinforcement), `open door <dir>` handling, combat detection (`is_in_combat`), and episode telemetry in `agent-py/runs/summaries.jsonl`.
- **MUD MCP Server (`agent-py/mud_mcp.py`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server reusing `TelnetClient` + `MemoryStore`, exposing `mud_connect`, `mud_act`, `mud_map`, and `mud_disconnect`, and appending a live transcript to `agent-py/runs/live.log` (`tail -f`).
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`.
- **Swift Agent (`agent/`)**: Native macOS 26+ `FoundationModels` CLI (`@Generable` `MudAction` + `NWConnection` Telnet client).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) struggle with open-ended MUD spatial reasoning and common-sense implications (`It is pitch black`, low HP `BLEEDING`, bare-handed combat).
- Heavy Python reflexes prop up small models but interfere with capable thinking models. A thin **MCP server** (`mud_connect`, `mud_act`, `mud_map`, `mud_disconnect`) + `live.log` side-pane (`tail -f`) lets frontier models (`agy`, Gemini CLI, Claude) play directly with full agency.

## Next Session Goals
1. In the restarted `agy` session, verify `tbamud` MCP tools are loaded and playtest `tbamud` live while watching `tail -f ~/Repos/MUD/agent-py/runs/live.log` in a split pane.
2. Commit `agent-py/mud_mcp.py`, `agent-py/mud_agent.py`, and updated `docs/`.
3. Pick the next harness/MCP learning experiment from `docs/plan.md` (e.g., macro skills, MCP resources, or thirst/hunger & recovery mechanics).
