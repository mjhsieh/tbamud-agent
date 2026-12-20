# Plan / Backlog

Single active TODO list. Completed milestones are collapsed at the bottom.

## Active TODOs

### 1. Hierarchical World Knowledge (3-tier RAG)
- [ ] **Tier 0 — Zone cards**: Compact structured summary per zone (name, level range, entry route, services like `Bakery`/`Weapon Shop`/`Guild`, global hazards like *East Gate locks at night* or *cityguards assist citizens*).
- [x] **Tier 1 — Room graph**: Deterministic BFS `goto` and `EXITS:` retrieval backed by `agent-py/memory_agy.json` (`ttl_hours=0.0`, atomic saves).
- [ ] **Tier 2 — Entity / sign / NPC snippets**: Record `read sign`/board text and NPC trigger facts keyed by room/keyword; inject *only* the matching 1–2 lines into `policy.py` prompts.
- [ ] **World digest export**: Script to generate a readable Markdown guide from `memory_agy.json` + zone cards (for demo/storytelling, outside `apfel`'s prompt).

### 2. Inventory, Vendor & NPC Rules
- [ ] **Protected item whitelist**: Never sell/junk `teleporter`, `canteen`, `danish`, `potato`, `torch`, or `lantern`.
- [ ] **Full-bag handler**: When `"you can't carry that many items"` appears, visit a shop, `value` unprotected bag items, `sell` if `> 0`, `junk` if `0`.
- [ ] **Vendor rule**: `list` → keep food gold reserve (e.g. `30g`) and confirm before spending `>50%` gold.
- [ ] **NPC interaction cues**: Trigger `practice` on level-up; `ask`/`say` only on quest/dialogue cues rather than random chatter.

### 3. Harness & Code Hygiene
- [ ] **Structural mob/object classification (`agy-opus-2026-12-19.md` #5)**: Inspect tbaMUD's ANSI codes in `src/act.informative.c` (`color` is already `on`) and classify NPCs vs. floor objects before stripping ANSI.
- [ ] **Pin tbaMUD commit/tag in `server/Dockerfile`** (`agy-opus-2026-12-19.md` #1 — currently `git clone --depth 1` unpinned `HEAD`).
- [ ] **Tighten `MemoryStore` migration rule** (`agy-opus-2026-12-19.md` #2 — currently wipes *all* rooms if a single key has exits without ending in `]`).
- [ ] **Add replay tests** (`opencode-deepseek-2026-12-17.md` #10 — `login_tbamud`, `read_turn` debounce loop, multi-step `goto`/door failure).
- [ ] **Consolidate docs layout** (`docs/README.md` — add open/fixed status per finding inside `docs/reviews/`; migrate flat docs to `docs/decisions/`).

### 4. Gameplay
- [ ] Explore Level 6+ zones (`Miden'Nir` `4-10`, `River Island Of Minos` `4-25`, or deeper into `Haon Dor` / `The Great Chain Of Naris`).

---

<details>
<summary>Completed (P0–P2 &amp; 2026-12-19 Review)</summary>

### From `docs/reviews/agy-opus-2026-12-19.md`
- [x] #1 Named volume `tbamud-lib:/opt/tbamud/lib` and `127.0.0.1:4000:4000` bind in `server/compose.yaml`.
- [x] #2 `ttl_hours=0.0` default (in `MemoryStore`, `MudSession.connect`, and MCP `handle_tool_call`) + atomic `save()` with `.bak` fallback.
- [x] #3 `_goto_target()` arrival gating in `recover()` + explicit unmapped-target flags.
- [x] #4 `HINT:` logging, adherence metric, and `hint_only: true` mode in `mud_autopilot` (verified `100%` live).
- [x] #6 Immediate `ConnectionError` on Telnet EOF and clean `self.client = None` reset in `MudSession.act`.
- [x] #7/#8/#9/#10 Guardrail triggers in `docs/learnings.md`, `sanitize=True/False`, `llm.py`/`policy.py` split with hot reload, `TBAMUD_PASSWORD`, `initialize` version negotiation, root `README.md`, and `handoff.md` refresh.

### P0 — Completed
- [x] **Run telemetry (`runs/summaries.jsonl`)**: Log `start` vs `final` (`xp`, `gold`, `level`, `hp`, `rooms_discovered`, `deaths`, `wall_seconds`, `xp_per_min`) per episode.
- [x] **Goal priority (`XP > HP > Equipment > Coin > Exploration`)**: Updated `SYSTEM_PROMPT` and starter commands (`score`, `eq`, `i`).
- [x] **Repeated `look <target>` guard**: Catch consecutive identical `look <dir/target>` commands (outside combat).
- [x] **Door handling (`open door/gate/grate <dir>`)**: Open closed doors/gates/grates automatically before marking `<dir>` as `failed`.
- [x] **MUD MCP Server (`agent-py/mud_mcp.py`) + `runs/live.log` side-pane**: Stdlib-only `stdio` MCP server (`mud_connect`, `mud_act`, `mud_map`, `mud_autopilot`, `mud_disconnect`) registered in `~/.gemini/config/mcp_config.json` and restricted to `REPO_ROOT`.
- [x] **Live MCP playtest in `agy`**: Verified live playtest, `mud_autopilot` (`apfel --schema`), and `tail -F ~/Repos/MUD/agent-py/runs/live.log`.
- [x] **Thirst & hunger (`mud_mcp.py`)**: Track `hungry`/`thirsty` state (`Needs: ...`), canteen-first thirst recovery, and `recover` / `goto <room>`.
- [x] **Memory-consolidated skills (`goto <room>`, `recover`) & room-key disambiguation**: BFS `MemoryStore.find_path`, asymmetric exit pruning, `title | first_desc [exits]` keys, and `thirst > hunger > coins` preference (`GEMINI.md` + `mud_mcp.py`).
- [x] **Gear compare & trade pattern**: Armor AC comparison via `remove`/`wear`/`score`, weapon comparison via `value <item>`, and `sell <item>` at Armory / Weapon Shop.
- [x] **Reorder `apfel_action_schema.json` (`thought` -> `command` -> `note`) + offline `apfel` eval set**: `eval_apfel.py` (`11/12` on `apfel`, `12/12` baseline).
- [x] **Fix 5 harness bugs & add `unittest` replay tests**: Fixed XP regex (`one lousy`), canonical skip names, `COMBAT_MARKERS`/`FAILURE_MARKERS`, `recover` check, and `goto` pre-check (`test_mud_harness.py`, now `40/40`).

### P1 — Medium Impact
- [x] **Simplify `APFEL_SYSTEM_PROMPT` & remove hardcoded Midgaard/mob knowledge**: Single prioritized `HINT` line backed by `find_path`, `_recovery_hint`, and stored `mob_consider` ratings (`11/12` on `eval_apfel.py`).
- [x] **Split `mud_agent.py` into `mud_lib/` + thin CLI frontends** (`telnet.py`, `parser.py`, `memory.py`, `llm.py`, `policy.py`).
- [x] **Low-HP & stamina recovery**: Sleep/wait/score hysteresis in `MudSession.recover()` and `mud_lib/policy.py`.
- [x] **Non-LLM baseline policies (`--policy random | script`)**: Fast deterministic/random modes for testing Telnet, login, map, and respawn without model latency.

### P2 — Longer-Term
- [x] **Item inspection & `teleporter` / `help zones`**: `parse_zones`, `MemoryStore.update_zones` / `recommend_zone`, and `teleporter` hint.
- [x] **Light sources**: `light_out` tracking, `'hold torch'` hint, and `hold torch` / `buy torch` recovery in `MudSession.recover()`.
- [x] **Structured entity/combat memory & post-session reflection (v2)**: `mob_yield` (kills, XP, gold, rooms) surfaced in `mud_map` (`Top Yield Mobs`).
- [x] **Live dashboard (`agent-py/dashboard.py`)**: Zero-dependency web UI for room map, `live.log`, monsters, and score.
- [x] **Guard/vendor protection & `sac corpse`**: Skip fighting near `cityguard`/`peacekeeper` and protected vendor/guild NPCs; sacrifice empty corpses.

</details>
