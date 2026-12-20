# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore` with `title | first_desc [exits]` keys, asymmetric reverse-edge pruning, `unexplored_exits`, `find_path`, `mob_consider` level-aware safety, `mob_yield`, `recommend_zone`).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`).
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`), `mud_act` (supports `wait`, `goto <room>`, `recover`), `mud_map`, `mud_autopilot` (delegates N turns to local `apfel --schema --permissive` CLI with `stdin=DEVNULL`, `thought`-first schema, `HINT` adherence logging, optional `hint_only: true`, conditional `PERSONALITY`, `EXITS`/`Food` context), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`33/33` passing) and `agent-py/eval_apfel.py` (12-case eval with `--baseline-only`, `--blind`, and `--api-url`).
- **Character Progress (`Agy`)**: Level 4 (`Agy the Fighter`, `57/57 HP`, `100M`, `81V`, `59` rooms mapped in `agent-py/memory_agy.json` as of `2026-12-19`, `autodoor`/`autokey`/`autoloot`/`autogold` enabled, currently at `The Plains [e,n,s]`).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.

## Completed From `docs/antigravity-opus-review.md`
- [x] #1 Named volume `tbamud-lib:/opt/tbamud/lib` and `127.0.0.1:4000:4000` bind in `server/compose.yaml`.
- [x] #2 `ttl_hours=0.0` default (in `MemoryStore`, `MudSession.connect`, and MCP `handle_tool_call`) + atomic `save()` with `.bak` fallback.
- [x] #3 `_goto_target()` arrival gating in `recover()` + explicit unmapped-target flags.
- [x] #4 `HINT:` logging, adherence metric, and `hint_only: true` mode in `mud_autopilot` (verified `5/5 (100%)` live).
- [x] #6 Immediate `ConnectionError` on Telnet EOF and clean `self.client = None` reset in `MudSession.act`.
- [x] #7/#9/#10 Guardrail triggers in `docs/learnings.md`, `sanitize=True/False` parameter, `TBAMUD_PASSWORD` env var, `initialize` version negotiation, root `README.md`, and `handoff.md` refresh.

## Remaining / Next Session Goals
1. **Structural mob/object classification (#5)**: Test `color complete` in tbaMUD and classify NPCs vs. floor objects using ANSI color codes before stripping them.
2. **Optional refactor (#8)**: Split `agent-py/mud_mcp.py` into `mud_lib/session.py`, `mud_lib/policy.py`, `mud_lib/llm.py`, leaving `mud_mcp.py` as a thin transport.
3. **Gameplay**: Explore `The Plains` and Level 4+ zones (`Miden'Nir` `4-10`, `River Island Of Minos` `4-25`).
