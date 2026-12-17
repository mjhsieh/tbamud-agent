# Plan / Backlog (Prioritized)

## P0 — Completed
- [x] **Run telemetry (`runs/summaries.jsonl`)**: Log `start` vs `final` (`xp`, `gold`, `level`, `hp`, `rooms_discovered`, `deaths`, `wall_seconds`, `xp_per_min`) per episode.
- [x] **Goal priority (`XP > HP > Equipment > Coin > Exploration`)**: Updated `SYSTEM_PROMPT` and starter commands (`score`, `eq`, `i`).
- [x] **Repeated `look <target>` guard**: Catch consecutive identical `look <dir/target>` commands (outside combat).
- [x] **Door handling (`open door <dir>`)**: When movement returns `"The door seems to be closed."`, try `open door <dir>` once before marking `<dir>` as `failed`.
- [x] **MUD MCP Server (`agent-py/mud_mcp.py`) + `runs/live.log` side-pane**: Stdlib-only `stdio` MCP server (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot`, `mud_disconnect`) registered in `~/.gemini/config/mcp_config.json` and restricted to `REPO_ROOT`.
- [x] **Live MCP playtest in `agy`**: Verified live playtest, `mud_autopilot` (`apfel --schema`), and `tail -f ~/Repos/MUD/agent-py/runs/live.log`.

## P1 — Medium Impact (Next)
- [x] **Thirst & hunger (in `mud_mcp.py`)**: Track `hungry`/`thirsty` state (`Needs: ...`), surface recovery hints (`recall` -> fountain / Bakery), and add `eat`/`drink`/`buy` rules to `APFEL_SYSTEM_PROMPT`. *(Still open for standalone `mud_agent.py` if needed.)*
- [x] **Memory-consolidated skills (`goto <room>`, `recover`) & room-key disambiguation**: BFS `MemoryStore.find_path`, asymmetric exit pruning, `title | first_desc [exits]` keys, and `thirst > hunger > coins` preference (`GEMINI.md` + `mud_mcp.py`).
- [x] **Gear compare & trade pattern**: Armor AC comparison via `remove`/`wear`/`score`, weapon comparison via `value <item>`, and `sell <item>` at Armory / Weapon Shop.
- **Low-HP & stamina recovery**: `rest` / `sleep` in a safe room when HP or movement (`V`) is low, then `stand`.
  - *Why*: Prevents getting stranded at `5V` or dying from entering fights at low HP.
- **Generic macro skills (`goto <room>`, `heal`, `loot`)**: Let the LLM pick high-level skills while Python executes multi-step mechanics via `MemoryStore` BFS.
  - *Why*: Reduces cognitive load on 3B–8B models and avoids multi-turn navigation drift.
- **Non-LLM baseline policies (`--policy random | script`)**: Fast deterministic/random modes for testing Telnet, login, map, and respawn without model latency.
  - *Why*: Speeds up regression testing when changing harness mechanics.

## P2 — Lower Priority / Longer-Term
- **Item inspection & `teleporter`**: Inspect/take useful items (e.g. `the teleporter` in `The Reading Room`) to recall to Midgaard when stuck/low HP, and check `help zones`.
  - *Why*: Big quality-of-life boost for recovery and zone selection, but depends on reliable item/inventory handling first.
- **Light sources**: Prioritize looting/holding a `torch` / `lantern` to avoid pitch-black rooms.
  - *Why*: Nice safeguard, though dark-room rotation already helps recover.
- **Structured entity/combat memory & post-session reflection (v2)**: Track mobs, `consider` results, and XP/gold yield per room, and consolidate facts between sessions.
  - *Why*: Cleaner long-term RAG once the single-episode loop and telemetry are solid.
