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

## P0 — Next (Per `docs/review.md`)
- **Reorder `apfel_action_schema.json` (`thought` -> `command` -> `note`) + offline `apfel` eval set**: Pull 20–30 real game states from `runs/live.log`, score `ask_apfel_cli` before/after schema & prompt changes, and compare against a scripted baseline.
- **Fix 5 harness bugs & add `unittest` replay tests**:
  1. Handle `"You receive one lousy experience point."` in XP regex (`record_mob_xp`).
  2. Align `mob_xp` names with `_combat_hints` so 0-XP mobs aren't still suggested.
  3. Tighten overly broad `COMBAT_MARKERS` (`"you try to"`, `"you hit"`) and `FAILURE_MARKERS` (`"Huh!"`).
  4. Replace `"what"` in `MudSession.recover` with `"You don't seem to have"`.
  5. Check `find_path` feasibility before calling `recall` in `goto` (or clarify fallback).

## P1 — Medium Impact
- [x] **Simplify `APFEL_SYSTEM_PROMPT` & remove hardcoded Midgaard/mob knowledge**: Single prioritized `HINT` line backed by `find_path`, `_recovery_hint`, and stored `mob_consider` ratings (`11/12` on `eval_apfel.py`).
- [x] **Split `mud_agent.py` into `mud_lib/` + thin CLI frontends** (`telnet.py`, `parser.py`, `memory.py`).
- [x] **Low-HP & stamina recovery**: `rest` / `sleep` in a safe room when HP or movement (`V`) is low, then `stand` (`parse_score_stats` `mv` tracking, `MudSession.recover`, and `_prioritized_hint`).
- [x] **Non-LLM baseline policies (`--policy random | script`)**: Fast deterministic/random modes for testing Telnet, login, map, and respawn without model latency.

## P2 — Longer-Term
- **Item inspection & `teleporter` / `help zones`**: Automate inspecting/taking `the teleporter` and choosing capitalized zones by level.
- **Light sources**: Prioritize looting/holding a `torch` / `lantern` to avoid pitch-black rooms.
- **Structured entity/combat memory & post-session reflection (v2)**: Track mobs, `consider` results, and XP/gold yield per room across sessions.
