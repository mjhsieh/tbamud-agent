# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)
**Last updated**: 2026-12-29 — synced at HEAD `73da306`.

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64, pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`). Local tbaMUD source checkout is at `~/Repos/GitHub/tbamud`.
- **Shared Library (`agent-py/mud_lib/`)**:
  - `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`).
  - `parser.py` (`parse_room`, `parse_room_details` with full normalized-description fingerprint, `parse_room_items`, `parse_room_clues` for static signs/plaques/notices, `parse_inventory_items`, `parse_equipment_items`, `parse_identify_output`, `is_in_combat` ending combat on `dead! r.i.p.` without another active attacker, `parse_score_stats`, `parse_zones`).
  - `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, `DEFAULT_ZONE_CARDS` including `chessboard` `12-20`, `find_path` with virtual `teleport <zone>` edges and `satisfied_reqs` (`boat`, `key`, `teleporter`, `level_N`), `effective_failed_commands`/`_edge_meta_reopens` (`300s` TTL), `resolve_room_key` collision disambiguation `... [exits] #<hash>`, `record_failure` refreshing `edge_meta.last_verified`, `mob_consider` + NPC `role`/`alignment`, `mob_yield`, `snippets`, `deaths`).
  - `llm.py` (`DEFAULT_API_URL` `http://127.0.0.1:11434/api/chat`, `DEFAULT_MODEL` `gemma4:e2b-mlx`, `_post_chat_completion` shared by `ask_openai` and `classify_npc_role_apfel` defaulting to Ollama `gemma4:e2b-mlx` with `think=false`, `format=schema`, `num_ctx=8192`; `ask_apfel_cli` + `sanitize_for_apfel`).
  - `skills.py` (`SkillRegistry` + `LightManagementSkill`, `AutoToggleSkill` enabling `AutoLoot`/`AutoGold`/`AutoSac`, `PostDeathRecoverySkill` targeting `The Reading Room` + ATM + `The Weapon Shop`, `BankingAndUpgradeSkill`, `InventoryCleanupSkill` with ground-coins `get coins`, `wear all`, `wield <kw>`, shop `identify`/`sell`/`sac`, `NeedsRecoverySkill`, and `agent-py/skills/*.json`).
  - `policy.py`, `guards.py`, `prompt.py` (`prioritized_hint` + `unknown_npc_keyword` in `policy.py`; `build_apfel_prompt` with `use_examples`/`rich_context`/`LESSONS:` in `prompt.py`; `is_protected_npc`, `resolve_guardrail_command`, `apply_post_llm_guards`, `guard_*` in `guards.py`).
  - `fewshot.py` (`FewShotIndex` indexing clean non-guardrail positive-outcome turns from `runs/gameplay.jsonl`).
  - `session.py`, `session_state.py`, `session_nav.py`, `session_logging.py` (`MudSession`, `classify_guard_intervention` / `compute_guard_intervention_stats`, `eq`/`bag` sync on `wear`/`wield`/`sell`/`sac`, `room_clues`, `level_N` zone-entry gating, `_just_considered_safe` preserved across `look <target>`, `check_api_reachable`).
  - `advisor.py` (stall-triggered advisor POC, disabled by default via `enable_advisor=False`).
- **MUD MCP Server (`agent-py/mud_mcp.py`)**: Thin `stdio` JSON-RPC 2.0 MCP server over `MudSession` (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot` defaulting to Ollama `gemma4:e2b-mlx` with `api_url`/`model`/`apfel_cli`/`enable_advisor` options, `mud_disconnect`), appending to `agent-py/runs/live.log` and `agent-py/runs/gameplay.jsonl`, with hot reload for `llm`, `advisor`, `skills`, `skills/*.json`, `guards`, `prompt`, and `policy` (restart MCP after editing `session*`, `memory.py`, `parser.py`, `fewshot.py`, or `mud_mcp.py`).
- **Dashboard (`agent-py/dashboard.py` + `agent-py/static/dashboard.html`)**: Stdlib local web UI (`http://127.0.0.1:8787`, default `--memory agent-py/memory_agy.json`, pass `--memory agent-py/memory_gemma.json` for `Gemma`) with interactive map, `live.log` + `/api/override`, `Monsters`, `Score` (with `Recent Deaths` and `Recent Runs` showing `XP/min`, `Revisit %`, `Ghost`, and `Guard %`), `Equipment`, and `Inventory`.
- **CLI Runner (`agent-py/mud_agent.py`)**: Defaults to `--api-url http://127.0.0.1:11434/api/chat`, `--model gemma4:e2b-mlx`, `--examples` (`rich_context=True`), with pre-flight `check_api_reachable()` and `--apfel-cli` / `--no-examples` ablation support.
- **Tests & Offline Eval**: **125/125** unit tests passing (`test_memory_and_parser.py`, `test_skills.py`, `test_policy.py`, `test_mud_harness.py`, shared `test_support.py`) and `eval_apfel.py` (**18 cases**: 10 hint + 8 judgment; defaults to Ollama `gemma4:e2b-mlx`, `--apfel-cli` opt-in; `gemma4:e2b-mlx`: `13/18` without `--examples` vs `11/18` with static `--examples`; live `summaries.jsonl` with `examples_enabled: true`: `0.0%` guard-intervention rate across latest runs).
- **Character Snapshots (`summaries.jsonl` / `memory_*.json`)**:
  - `Agy`: Level 7 (`90/90 HP`, `8,350 XP`, `112g`, `590` rooms mapped, at `The Great Chessboard Of Midgaard` archway `[e,w]`).
  - `Gemma`: Level 5 (`85/87 HP`, `18,164 XP`, `26g`, `AC 38/10`, `217` rooms mapped, wielding `a long sword`, wearing `the smelly hide of the Minotaur`, at `The Temple Of Midgaard`, carrying `a danish pastry` and `the teleporter`).

## Recent Commits
- `76fa19d` / `6dfe992` / `73da306` — "Trim the inventory" skill group: `jar`/`candle` light priority & finite-to-permanent upgrade, `value == 0` → `drop` → `sac`, and proactive shop-trim routing (`125/125` tests).
- `c60999f` — Recall out of no-exit rooms (`[ Exits: None!]`) before recovery and guardrail `0 HP` stunned wait.
- `8783b2c` — Split `dashboard.py` UI into `static/dashboard.html` and `policy.py` into `guards.py` / `prompt.py` / `policy.py`.
- `355ba53` / `0e81f62` / `8ab5516` / `61404f7` — Gear-switching & vendor-identify 4-step skill (`eq_slots`, `value`/`recite`, `_WEAR_FLAG_TO_SLOT` upgrade swaps, `torch`/`lantern` hot-swap).
- `3c1391b` — Align `eval_apfel.py`, `MudSession.autopilot()`, `mud_autopilot`, and `classify_npc_role_apfel()` with Ollama `gemma4:e2b-mlx` default (`123/123` tests) + record `use_examples` A/B eval results in `docs/plan.md`.
- `9c6fb53` — Split `test_skills_and_policy.py` into `test_skills.py` (17 tests) and `test_policy.py` (35 tests).
- `e1b549d` — `docs/plan.md`: clarify shopkeeper `identify` (`keeper->carrying`) vs `value` / `scroll of identify` mechanics.
- `38d3e6b` / `415f77d` — `docs/plan.md`: add gear-switching skill to `Next Up`; move goal-driven CLI to `Future`.
- `ad52f7a` / `09837cb` — `AutoToggleSkill` enabling `AutoLoot`/`AutoGold`/`AutoSac` and triggering `wear all` on autoloot.
- `fb212ef` — Preserve `_just_considered_safe` across `look <target>` inspection.
- `8a807c8` / `0f9c50a` — Gate too-high zone entry edges with `level_N` `edge_meta.requires` and prefer `recall` / `goto The Temple Square` over `rev` ping-pong.
- `b763787` — Track `room_visit_counts` + 20-room `recent_rooms` to break 10+ room rings.
- `9c4a6ec` / `1e614fe` / `998de5c` — Switch `mud_agent.py` default to `gemma4:e2b-mlx` (`/api/chat`, `num_ctx=8192`, `rich_context=True`) + pre-flight Ollama check.

## Known Issues / Watchouts
- **Hot reload scope**: `_reload_if_changed()` only reloads `llm`, `advisor`, `skills`, `skills/*.json`, and `policy` (not `session*.py`, `memory.py`, `parser.py`, `fewshot.py`, or `mud_mcp.py`).
- **Shopkeeper `identify` scope (`shop.c:413-425`)**: `shopping_identify()` only checks `keeper->carrying` (shop stock), not `ch->carrying` (arbitrary loot); use `value <item>` for carried loot sell price or `scroll of identify` for full carried stats.
- **Dashboard memory file**: `dashboard.py` defaults to `memory_agy.json`; pass `--memory agent-py/memory_gemma.json` when running `Gemma`.
- **Collision keys**: Always filter with `_key_has_exits_suffix()` so `... [exits] #<8hex>` collision rooms survive reloads.

## Next Steps
See [`plan.md`](plan.md).
