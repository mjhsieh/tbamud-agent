# Plan / Backlog (Prioritized)

## P0 — Completed
- [x] **Run telemetry (`runs/summaries.jsonl`)**: Log `start` vs `final` (`xp`, `gold`, `level`, `hp`, `rooms_discovered`, `deaths`, `wall_seconds`, `xp_per_min`) per episode.
- [x] **Goal priority (`XP > HP > Equipment > Coin > Exploration`)**: Updated `SYSTEM_PROMPT` and starter commands (`score`, `eq`, `i`).
- [x] **Repeated `look <target>` guard**: Catch consecutive identical `look <dir/target>` commands (outside combat).
- [x] **Door handling (`open door <dir>`)**: When movement returns `"The door seems to be closed."`, try `open door <dir>` once before marking `<dir>` as `failed`.
- [x] **MUD MCP Server (`agent-py/mud_mcp.py`) + `runs/live.log` side-pane**: Stdlib-only `stdio` MCP server (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot`, `mud_disconnect`) registered in `~/.gemini/config/mcp_config.json` and restricted to `REPO_ROOT`.
- [x] **Live MCP playtest in `agy`**: Verified live playtest, `mud_autopilot` (`apfel --schema`), and `tail -f ~/Repos/MUD/agent-py/runs/live.log`.
- [x] **Thirst & hunger (`mud_mcp.py`)**: Track `hungry`/`thirsty` state (`Needs: ...`), surface recovery hints, and add `recover` / `goto <room>`.
- [x] **Memory-consolidated skills (`goto <room>`, `recover`) & room-key disambiguation**: BFS `MemoryStore.find_path`, asymmetric exit pruning, `title | first_desc [exits]` keys, and `thirst > hunger > coins` preference (`GEMINI.md` + `mud_mcp.py`).
- [x] **Gear compare & trade pattern**: Armor AC comparison via `remove`/`wear`/`score`, weapon comparison via `value <item>`, and `sell <item>` at Armory / Weapon Shop.

## P0 — Next (Per `docs/reviews/agy-opus-2026-12-17.md`)
- [x] **Reorder `apfel_action_schema.json` (`thought` -> `command` -> `note`) + offline `apfel` eval set**: `eval_apfel.py` (`11/12` on `apfel`, `12/12` baseline).
- [x] **Fix 5 harness bugs & add `unittest` replay tests**: Fixed XP regex (`one lousy`), canonical skip names, `COMBAT_MARKERS`/`FAILURE_MARKERS`, `recover` check, and `goto` pre-check (`test_mud_harness.py`).

## P1 — Medium Impact
- [x] **Simplify `APFEL_SYSTEM_PROMPT` & remove hardcoded Midgaard/mob knowledge**: Single prioritized `HINT` line backed by `find_path`, `_recovery_hint`, and stored `mob_consider` ratings (`11/12` on `eval_apfel.py`).
- [x] **Split `mud_agent.py` into `mud_lib/` + thin CLI frontends** (`telnet.py`, `parser.py`, `memory.py`).
- [x] **Low-HP & stamina recovery**: `rest` / `sleep` in a safe room when HP or movement (`V`) is low, then `stand` (`parse_score_stats` `mv` tracking, `MudSession.recover`, and `_prioritized_hint`).
- [x] **Non-LLM baseline policies (`--policy random | script`)**: Fast deterministic/random modes for testing Telnet, login, map, and respawn without model latency.

## P2 — Longer-Term
- [x] **Item inspection & `teleporter` / `help zones`**: `parse_zones`, `MemoryStore.update_zones` / `recommend_zone`, and `teleporter` hint.
- [x] **Light sources**: `light_out` tracking, `'hold torch'` hint, and `hold torch` / `buy torch` recovery in `MudSession.recover()`.
- [x] **Structured entity/combat memory & post-session reflection (v2)**: `mob_yield` (kills, XP, gold, rooms) surfaced in `mud_map` (`Top Yield Mobs`).
