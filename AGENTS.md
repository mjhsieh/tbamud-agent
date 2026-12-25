# MUD Workspace Preferences

- When playing or interacting with `tbamud` in this repository, prefer the `tbamud` MCP tools (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot`, `mud_disconnect`) over raw `telnet` or ad-hoc socket scripts.
- Use `mud_autopilot` for multi-turn tactical delegation to `apfel`, and keep `runs/live.log` as the live session transcript.
- Player priority preference: solve `thirst > hunger > coins`; when neither thirst nor hunger is an issue, focus normally on collecting coins, gear, and XP.

## Using the tbaMUD MCP from OpenCode

- Inside `execute`, call the MCP tools through the `tbamud` namespace:
  - `await tools.tbamud.mud_connect({})`
  - `await tools.tbamud.mud_act({command: "..."})`
  - `await tools.tbamud.mud_map({})`
  - `await tools.tbamud.mud_autopilot({goal: "...", turns: 5})`
  - `await tools.tbamud.mud_disconnect({})`
- Use `mud_act` for one command or macro (`look`, `score`, `inventory`, `n/s/e/w/u/d`, `goto <room>`, `recover`, `wait`, `flee`, `consider <mob>`, `kill <mob>`, `get all corpse`).
- After each `mud_act`, read the `[STATE]` line (`Room`, `Exits`, `Unexplored`, `Needs`) plus the HP/MV prompt before deciding the next command.
- `goto <room>` follows the mapped BFS path and handles known doors/locks; `recover` solves thirst > hunger > rest/sleep. If `goto` reports no mapped path, explore manually or use `mud_map`.
- Prefer `mud_autopilot` with `turns: 3-5` (and `hint_only: true` for speed) for multi-turn `apfel` delegation; avoid `kill`/`attack` wording in apfel goals if Apple FoundationModels guardrails trip.
- Flee first if mid-combat, then `mud_disconnect({})` to save/quit cleanly.
- Do not use raw telnet or ad-hoc socket scripts; `agent-py/runs/live.log` is the live transcript.
- Editing `session.py`, `memory.py`, or `mud_mcp.py` requires restarting the `mud_mcp.py` server; only `policy.py`, `llm.py`, `advisor.py`, and skills hot-reload.
