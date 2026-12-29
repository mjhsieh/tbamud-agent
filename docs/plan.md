# Plan / Backlog

Single TODO list. **Open items first**; completed work is collapsed at the bottom.

## Open

### Next Up
- [ ] **"Trim the inventory" skill group (`LightManagementSkill` + `InventoryCleanupSkill`)** (`mud_lib/skills.py`, `mud_lib/session.py`, `skills/world_config.json`):
  - **Step 1 — Light-item recognition (`jar`, `candle`):** Expand `_find_spare_light()` to `("jar", "lantern", "torch", "candle")` (preferring permanent `brightly glowing jar` / `lantern` over finite `torch` / `candle`), and swap in a better light when `<used as light>` is a finite `torch`/`candle`.
  - **Step 2 — `value == 0` → `drop` + `sac` cleanup:** When shopkeeper `value <kw>` returns `0` coins (like `newbie vest` / `newbie dagger` / `jar` if already lit), emit `drop <kw>` → `sac <kw>` (or `junk <kw>`) instead of retrying `sell <kw>`.
  - **Step 3 — Proactive shop-trim routing & `score`-AC fallback:** When non-protected `bag_items` reaches a threshold (e.g., `>= 6` items) or `bag_full`, route to `The Armory` / `The Weapon Shop` to `value`/`sell`/`sac`, and optionally verify un-identified armor upgrades via `remove <old>` → `wear <new>` → `score` AC/HP comparison.

### Future / Nice-to-Have
- [ ] **Goal-driven CLI & natural-language goal parsing** (`mud_lib/policy.py`, `mud_agent.py`, optional `mud_cli.py`):
  - Parse natural-language goals (e.g. `"go hunt in the newbie zone"`, `"explore haon dor"`, `"buy a long sword"`) into a structured `{mode, target_zone/room, item}` spec using zone cards/aliases + optional LLM fallback.
  - Wire parsed goal targets into `prioritized_hint()` so deterministic routing (`goto <target>`) honors the requested zone/task instead of always defaulting to `_HUNT_TARGETS`, with an optional goal-REPL CLI to issue new goals interactively.
- [ ] **Standalone interactive web MUD client in `dashboard.py`** (`agent-py/dashboard.py`, `mud_lib/session.py`):
  - Add optional direct `MudSession` mode (behind a `threading.Lock`, via `--connect` or `POST /api/connect` / `POST /api/disconnect`) while preserving `override.queue` when watching `mud_agent.py`.
  - Route commands directly to `session.act()` (getting `MemoryStore` mapping, `goto`/`recover` macros, and `live.log` recording for human play), plus a lightweight background/poll socket drain for unsolicited ticks/combat/mob arrivals.
  - UI additions: Connect/Disconnect bar, command history (`↑`/`↓`), clickable `N/S/E/W/U/D` + `look`/`score`/`eq`/`inv` quick buttons, and optional `Autopilot N turns` handoff button.

### Gameplay & Recovery Priorities
- (All gameplay & recovery items completed.)

### Experimental: `apfel`/AFM Learning (Frozen Weights)
Goal: help a small stateless model (`apfel`/AFM, frozen weights) "learn" from play without weight updates. The harness carries the experience; AFM only sees a short, relevant digest. **Order: measure first (1), then static syntax examples (2), then dynamic retrieval (3), and only then a trimmed lessons renderer (4).** Keep a feature only if it beats the baseline.

Rationale (from reviewing real failures): most observed `apfel` failures were not missing knowledge but (a) tbaMUD syntax hallucinations (`get all gold`, `get gold coins`, `get all mace`, `clean corpse`, `ask value`, `buy value`) and (b) ignoring `HINT` (sailor `look`/`talk` loop, answering `Leave room -> 's'` with `e`). Boat/key/safety knowledge already lives in the ontology (`edge_meta`, `mob_consider`, `snippets`, `deaths`).

- [x] **1. Measurement first: guard-intervention rate + more eval cases** (`mud_agent.py`, `mud_lib/session_logging.py`, `dashboard.py`, `summaries.jsonl`, `eval_apfel.py`):
  - Added `classify_guard_intervention()` & `compute_guard_intervention_stats()` in `session_logging.py`, logged `guard_blocked`, `guard_translated`, `guard_interventions`, `guard_intervention_rate`, `avg_prompt_chars`, and `examples_enabled` (`--examples/--no-examples`) in `mud_agent.py` + `summaries.jsonl`, surfaced `Guard %` in `dashboard.py`, expanded `eval_apfel.py` to `18` cases (`10` hint + `8` judgment), and added `--log-metrics` (baseline on `runs/gameplay.jsonl`: `16.37%` across `501` LLM turns).
- [x] **2. Static curated `EXAMPLES:` syntax block** (`mud_lib/policy.py`, `mud_lib/session.py`, `mud_agent.py`, `eval_apfel.py`): Added `_STATIC_SYNTAX_EXAMPLES` (`get coins`, `get all corpse`, `sac corpse`, `identify <kw>`, `kill <kw>`) behind `use_examples=False` (`--examples/--no-examples`), sanitized via `sanitize_for_apfel()`. Ready to A/B measure against baseline.
- [x] **3. Dynamic few-shot retrieval of past successful turns** (`mud_lib/fewshot.py`, `mud_lib/policy.py`, `mud_lib/session.py`, `runs/gameplay.jsonl`):
  - Checked `runs/gameplay.jsonl*` corpus (`1,551` clean positive-outcome turns across 3 files), implemented `FewShotIndex` (filtering out `(guardrail:`, `(hint-only:`, `(blocked `, `(translated `, deaths, failures, and 2-step oscillations), and wired deterministic retrieval into `build_apfel_prompt(..., use_examples=True, fewshot_index=...)`.
- [x] **4. (Optional, trimmed) death-cause / blocked-reason renderer** (`mud_lib/policy.py`): Added `_render_ontology_lessons()` rendering `LESSONS:` directly from unsatisfied `edge_meta` (`requires`/`locked`) and current-room `deaths` (`killer_hint` sanitized via `sanitize_for_apfel()`), with no separate `lessons` store.
- Optional later: offline LoRA on an open model from `gameplay.jsonl` (out of scope for AFM, which has frozen weights).


---

<details>
<summary>Done (2026-12 active list)</summary>

- [x] **Split oversized modules** (`dashboard.py`, `mud_lib/policy.py`, `mud_lib/session_logging.py`):
  - Extracted inline UI from `dashboard.py` (now 208 lines) into `agent-py/static/dashboard.html` (581 lines).
  - Split `mud_lib/policy.py` (now 319 lines, tactical hint engine + backward-compatible re-exports) into `mud_lib/guards.py` (308 lines) and `mud_lib/prompt.py` (175 lines), and added `guards`/`prompt` to `_reload_if_changed()`. `124/124` unit tests pass.

- [x] **Gear-switching, vendor-identify & spare-light hot-swap** (`parser.py`, `session.py`, `skills.py`, `policy.py`, `skills/world_config.json`):
  - Added `parse_equipment_slots()`, `parse_value_output()`, scroll-compatible `parse_identify_output()`, and `eq_slots`/`item_values` tracking (`355ba53`).
  - Added `shop_type_items` in `world_config.json`; replaced invalid shop `identify <bag_item>` with `value <kw>` + `recite scroll <kw>` (`0e81f62`).
  - Added `_WEAR_FLAG_TO_SLOT` comparison (`ac_apply` / `avg_dmg`) with `remove <old>` → `wear`/`wield <new>` + `Equip better ...` guardrail (`8ab5516`).
  - Added proactive & burned-out `torch`/`lantern` hot-swap (`_find_spare_light`, `_worn_light_kw`, `Spare light in bag ->` guardrail); `124/124` unit tests pass.

- [x] **Align `eval_apfel.py`, `MudSession.autopilot()`, and `classify_npc_role_apfel()` with Ollama `gemma4:e2b-mlx` default** (`mud_lib/llm.py`, `mud_lib/session.py`, `mud_mcp.py`, `eval_apfel.py`, `mud_agent.py`): Shared `DEFAULT_API_URL` (`http://127.0.0.1:11434/api/chat`) & `DEFAULT_MODEL` (`gemma4:e2b-mlx`), extracted `_post_chat_completion()` in `llm.py`, added `api_url`/`model`/`apfel_cli` options to `MudSession`, `mud_autopilot`, and `eval_apfel.py` (`--apfel-cli` opt-in). `123/123` unit tests pass.

- [x] **A/B-evaluate `use_examples` on `gemma4:e2b-mlx`** (`agent-py/eval_apfel.py`, `agent-py/runs/summaries.jsonl`): On the 18-case offline eval, `gemma4:e2b-mlx` scored `13/18` (`hint 10/10, judgment 3/8`) without `--examples` vs `11/18` (`hint 10/10, judgment 1/8`) with static `--examples` (3 non-JSON responses on judgment cases); in live `mud_agent.py` runs (`summaries.jsonl`), `examples_enabled: true` (with `FewShotIndex`) recorded `0.0%` guard-intervention rate across the latest 5 runs (`114` LLM calls).

- [x] **Sync `docs/handoff.md` with current `HEAD`** (`docs/handoff.md`): Updated handoff snapshot to `e1b549d` (`122/122` tests, `18`-case eval, `gemma4:e2b-mlx` default, `AutoToggleSkill`, `level_N` gating, `FewShotIndex`, `LESSONS:`, and `Agy`/`Gemma` state).

- [x] **Equip carried armor when nearly naked** (`session.py`, `session_state.py`, `skills.py`): When `eq_checked` and `len(eq_items) <= 2` and `bag_items` holds armor (`vest`, `sleeves`, etc.), `InventoryCleanupSkill` emits `Wear carried gear -> use 'wear all'` once (`_wear_all_checked`).

- [x] **Inventory & gear management (`wear` / `wield` / `identify` / `sell` / `sac`)** (`parser.py`, `policy.py`, `session.py`, `session_state.py`, `skills.py`): Added `loot_equip_pending` (`wear all` after non-coin corpse loot), `parse_identify_output()` + `identified_items` cache, shopkeeper `identify` comparison (`remove` weaker wielded weapon vs `sell` weaker spare gear vs `sac` worthless), and generalized `get all <non-container>` blocking.

- [x] **Post-death recovery goal** (`parser.py`, `session.py`, `skills.py`): Added `parse_equipment_items()`, `equipment` in `_kickoff_state()`, `needs_post_death_recovery()` (death or almost-empty `inventory` + `eq`), and `PostDeathRecoverySkill` (`priority 38`: check teleporter at `The Temple Of Midgaard` -> check ATM `balance` / withdraw -> buy & `wield` starter `dagger` at `The Weapon Shop`).

- [x] **Harden advisor POC before enabling** (`mud_lib/advisor.py`, `mud_mcp.py`): Sanitized `killer_hint` via `sanitize_for_apfel()` in `build_advisor_prompt()`, passed `satisfied_reqs=session._satisfied_edge_reqs()` into `find_path()` in `advise_goal_apfel()`, and exposed `enable_advisor` (default `False`) on `mud_autopilot` in `mud_mcp.py`.

- [x] **Deduplicate `autopilot` / `mud_agent.py` guardrail & step loop** (`policy.py`, `session.py`, `mud_agent.py`): Extracted `resolve_guardrail_command()` and `apply_post_llm_guards()` into `policy.py` and wired both `MudSession.autopilot()` and `mud_agent.py` through them (`unlock ` guardrail included).

- [x] **Add `recover` to deterministic guardrails**: Added `"recover"` to the deterministic guardrail tuple in `MudSession.autopilot()` (`session.py`) and `mud_agent.py`, with `test_recover_hint_enforced_by_guardrail` verifying `LLM` is bypassed on low-stamina/HP `recover` hints.
- [x] **Live-validate HEAD & enforce `Follow path ->` guardrail**: Ran 60-turn `mud_agent.py` validation (`20->90 HP`, 0 `attack`/death errors, `revisit_ratio: 0.917`), traced the `Market Square <-> Main Street` loop to `apfel` ignoring `Follow path -> use 'w'`, and added `Follow path ->` to the deterministic guardrail in `session.py` and `mud_agent.py`.
- [x] **Fix remaining doc drift** (`docs/plan.md`, `docs/handoff.md`): Corrected `eval_apfel.py` Done bullet to `13` cases (`5` hint + `8` judgment), refreshed `Agy` snapshot numbers from `memory_agy.json`/`summaries.jsonl`, clarified `enable_advisor` is not exposed as an MCP parameter on `mud_autopilot`, and retained the `_key_has_exits_suffix()` collision watchout.
- [x] **Ontology: Obstacle/Key `blocks` & `unlocks` mapping** (`memory.py`, `session.py`, `policy.py`): Recorded `obstacle` + `requires="key"` on locked edges, allowed carried keys (`_satisfied_edge_reqs()`) to reopen locked edges in BFS, added `Key unlocks <obstacle> -> use 'unlock <obstacle> <dir>'` hints, and added `unlock -> open -> move` retry in `auto_open_door_if_closed()`.
- [x] **Ontology: Structured `contains` tracking for room & corpse items** (`parser.py`, `session.py`, `skills.py`, `room_recipes.json`): Added `parse_room_items()`, `room_items` / `unlooted_corpses` / `empty_corpses` / `corpse_loot_done` / `corpse_sac_done` state in `MudSession`, and gated `corpse_loot` / `corpse_sac` hints so stale corpse hints don't re-fire.
- [x] **Ontology: Ghost-exit & edge-fidelity telemetry** (`session.py`, `mud_agent.py`, `dashboard.py`): Counted `"Alas, you cannot go that way"` moves in `MudSession.ghost_exits`, logged `ghost_exits` to `summaries.jsonl`, and surfaced `Ghost <n>` alongside `Revisit %` in `dashboard.py`.
- [x] **Ontology: Virtual `teleport <zone>` edges in `find_path()`** (`memory.py`, `session.py`): Added `teleport_targets` (`record_teleport` / `get_teleport_targets`), `"teleporter"` in `MudSession._satisfied_edge_reqs()`, and virtual `teleport <zone>` / `recall` edges in `MemoryStore.find_path()` when `"teleporter"` is satisfied and walking is longer or disconnected.
- [x] **Split oversized modules & test file** (`session.py`, `test_mud_harness.py`): Extracted `session_logging.py`, `session_state.py`, and `session_nav.py` mixins from `session.py` (`1,172` → `~625` lines), and split `test_mud_harness.py` (`2,751` lines) into `test_support.py`, `test_memory_and_parser.py`, `test_skills_and_policy.py`, and `test_mud_harness.py` (`122/122` passing).
- [x] **Move world-specific constants to `agent-py/skills/` & archive old reviews** (`skills.py`, `policy.py`, `docs/reviews/`): Externalized Midgaard item/vendor/edible/zone-NPC/hunt-target tables into `agent-py/skills/world_config.json` via `load_world_config()`, and archived 2026-12-17/19 reviews under `docs/reviews/archive/`.

- [x] **Reconcile `failed` edges with `edge_meta` lock/key state** (`e2ea50c`): Added `effective_failed_commands()`/`_edge_meta_reopens` so expired lock TTLs and satisfied `requires` reopen failed movement edges while non-movement failures remain; `_mark_blocked_step()` keeps the mapped neighbor; wired satisfied requirements through hints/prompts/guards; regression tests cover real blocked-step paths and requirement release.
- [x] **Room-key collision / fingerprint disambiguation** (`81a95c7`): `parse_room_details()` hashes the full normalized description and `MemoryStore.resolve_room_key()` assigns stable `... [exits] #<8hex>` keys to colliding rooms while legacy entries adopt the first fingerprint; reload filter preserves collision keys (`_key_has_exits_suffix`); regression tests cover parser fingerprints, key stability, Midgaard↔forest route traversal both ways, and save/reload. Live-verified `Inside The West Gate` ↔ `The Edge Of The Forest` via `goto` after MCP restart.
- [x] **`get_mob_role()` last-word alias collision fix**: Restricted multi-word role fallback in `MemoryStore.get_mob_role()` to exact matches or single-word role entries (e.g. `lumberjack` → `john the lumberjack`), and required consensus for single-word queries (verified against `tbamud` `*.mob` collisions like `pet shop boy` vs `tim thief boy`).

- [x] **Duplicate forest room key loop fix** (`43f338b`): `MemoryStore.record_move()` and `_sync_room_from_text()` now record self-loop / duplicate-key moves when `move_dir in exits`, clearing explored maze exits from `unexplored_exits`.
- [x] **Zone-travel / hunting hint when town is mapped** (`5bf5365`): When `Needs=none`, HP is healthy, and Midgaard has no unexplored exits, suggest `goto <recommended L7-10 zone>` (`The Edge Of The Forest`, `The Plains`, or `The Grand Sewer`).
- [x] **Gameplay safety fixes** (`34db30f`): Hard `consider <npc>` guardrail, tighter severe-damage flee (`massacres/obliterates/annihilates you`, `panic! you couldn't escape`, single-turn `>=30% max_hp` drop), and death-location telemetry in `MemoryStore.data["deaths"]`, `summaries.jsonl`, `gameplay.jsonl`, `mud_map`, and `dashboard.py`.
- [x] **Hunger / stamina recovery loop fixes** (`cee351e`): `NeedsRecoverySkill.execute()` rests first when `_needs_rest()` and skips `_thirst_blocked()`/`_hunger_blocked()`; cooldowns no longer decrement inside `_in_macro` (`goto`/`recover`); `_goto_target()` aborts on `mv <= 5` or `"You are too exhausted"` without blacklisting the exit; `auto_open_door_if_closed()` removes locked edges via `_mark_blocked_step()`; and sleeping no longer wakes at `mv <= 10` or for unreachable needs (`mv_resume = max(20, 25% max_mv)`).

- [x] **Guard invalid LLM commands and enforce open-door hints**: `guard_invalid_command()` blocks bare `eat`/`drink`/`fill`/`taste` and unsupported `search`; open-door hints are forced deterministically, repeated closed-door hints after a failed `open` are suppressed, and prompt rules were tightened.
- [x] **Skip failed edges in map BFS and record blocked doors**: `find_path`, `unexplored_exits`, and `next_step_to_unexplored` skip canonical `failed` directions; `record_move` clears failed directions; locked/closed markers are recorded in `FAILURE_MARKERS` and `_mark_blocked_step()` records blocked doors.
- [x] **Fix stale hot-reloaded default personality & hallucinated consumption**: `MudSession.personality` starts empty (resolved dynamically), and prompt building recognizes empty/legacy default personalities as default so `Needs=none` replaces the personality/goal bait. Added `guard_unneeded_consumption()` to block `drink`/`fill` when not thirsty and `eat`/`taste` when not hungry, wired into both autopilot and CLI paths; 45-turn live validation produced 0 consumption/search hallucinations.
- [x] **Keyword-alias NPC role lookup**: `MemoryStore.get_mob_role()` falls back to matching the last keyword so a `peaceful` role stored under `lumberjack` applies to a `john the lumberjack` consider entry, preventing safe-XP kill hints for neutral/friendly NPCs.
- [x] **Outcome metrics & JSONL rotation** (`opencode-deepseek-2026-12-23.md` #5/#6/#7): Added `rotate_file_if_needed()` for `gameplay.jsonl` and `summaries.jsonl`, surfaced `Recent Runs` (`XP/min`, `gold_gain`, `kills`, `deaths`) in `dashboard.py`, and refreshed/date-stamped `docs/handoff.md`.

- [x] **Skill-layer isolation & LLM skill synthesis** (`opencode-deepseek-2026-12-23.md`): Defined `Skill`/`SkillRegistry`, extracted all 5 core skills, added declarative `agent-py/skills/*.json` recipes + hot-reload, tightened `apfel` `thought` budget, and added offline skill synthesis + schema/replay/unittest gating in `agent-py/propose_skills.py`.

- [x] **Expand `eval_apfel.py` beyond hint-following** (`opencode-deepseek-2026-12-23.md` #4): Reorganized `EVAL_CASES` into `13` cases (`5` hint + `8` no-`HINT` tactical judgment cases) with separate hint/judgment subtotals (`Apfel: 10/13` vs `Baseline: 5/13`).

- [x] **Document `tbaMUD`/Midgaard scope & tidy `.gitignore`** (`opencode-deepseek-2026-12-23.md` #3/#7): Added explicit Midgaard/world-specific scope section to `README.md` and `.bak` ignore rules to `.gitignore`.

- [x] **Extract `MudSession` into `mud_lib/session.py`** (`opencode-deepseek-2026-12-23.md` #2): Moved `MudSession`, `_reload_if_changed`, `_get_code_version`, `FAILURE_MARKERS`, and `_find_edible_keyword` into `agent-py/mud_lib/session.py`, keeping `mud_mcp.py` as a thin MCP JSON-RPC transport with re-exports for compatibility.

- [x] **Tier 0 — Zone cards**: Compact `zone_cards` (`DEFAULT_ZONE_CARDS`, `upsert_zone_card`, `find_zone_card`, `format_zone_card`) in `mud_lib/memory.py`, surfaced in `mud_map` and as a single `ZONE:` line in `mud_lib/policy.py`.
- [x] **Tier 1 — Room graph**: Deterministic BFS `goto` and `EXITS:` retrieval backed by `agent-py/memory_agy.json` (`ttl_hours=0.0`, atomic saves).
- [x] **Tier 2 — Entity / sign / NPC snippets**: `record_snippet()` / `get_snippets()` in `mud_lib/memory.py`, auto-recorded on `read <target>` in `mud_mcp.py`, injected as max 2 `FACTS:` lines in `mud_lib/policy.py`.
- [x] **World digest export**: `agent-py/export_world_digest.py` generates a Markdown world guide from `memory_agy.json` + zone cards (outside `apfel`'s prompt).
- [x] **Protected item whitelist**: `PROTECTED_ITEMS` + `is_protected_item()` in `mud_lib/policy.py` (`teleporter`, `canteen`, `danish`, `potato`, `torch`, `lantern`).
- [x] **Full-bag handler**: `parse_inventory_items()` in `mud_lib/parser.py`, `bag_full` flag in `MudSession`, and bag-full hint in `mud_lib/policy.py` (clear via `sell`/`junk`/`drop`/`eat`).
- [x] **Vendor rule**: `can_afford_purchase(gold, price, reserve=30)` enforcing the `30g` food reserve and `>50%` confirmation check.
- [x] **NPC interaction cues**: `practice_pending` flag on level-up + `'practice'` hint at the guildmaster.
- [x] **Structural mob/object classification (`agy-opus-2026-12-19.md` #5)**: `TelnetClient.last_raw` / `MudSession.last_raw_output` preserve raw ANSI codes; `classify_entity_line_ansi()` in `mud_lib/policy.py` classifies green (`32`/`92`) as objects and yellow (`33`/`93`) as mobs with `skip_words`/`mob_verbs` fallback.
- [x] **Flee on unsafe `mob_consider` combatant**: In `mud_lib/policy.py`, immediately hint `'flee'` during combat if an attacker matches an entry in `mob_consider` with `is_mob_safe(mob, level) is False` (unit-tested in `test_flee_on_unsafe_mob_consider_combatant`).
- [x] **Add replay tests** (`opencode-deepseek-2026-12-17.md` #10 — `login_tbamud`, `read_turn` debounce loop with split IAC/ANSI & partial EOF, and multi-step `goto` auto-open/locked-door abort).
- [x] **Dark-room handling**: Track `last_move_dir` so `"don't seem to have a torch"` backs out even after `hold torch` overwrites `last_command`, and swap burned-out torches (`remove torch` → `hold torch`) when in a lit room.
- [x] **Pin tbaMUD commit/tag in `server/Dockerfile`** (`agy-opus-2026-12-19.md` #1 — pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`).
- [x] **Combat pacing & miss-marker fixes**: Added `full-circle kick`, `you miss your kick`, `you stab `, `you crush `, `you pound ` to `COMBAT_MARKERS`; added `40%` `max_hp` flee threshold; alternated `kick` → `wait` (2s) in combat so commands don't stack behind `WAIT_STATE`.
- [x] **First-encounter `look <npc>` + LLM role classification**: `Inspect NPC -> use 'look <npc>'` runs once on safe/unclassified NPCs, `classify_npc_role_apfel()` (`apfel_npc_role_schema.json`) classifies `monster`/`peaceful`/`vendor`/`guard` + alignment, and `MemoryStore` caches it so `peaceful`/`vendor`/`guard` NPCs are skipped without hardcoding names.
- [x] **Unlearned `kick` guard**: `MudSession.has_kick` disables `kick` hints on `"You have no idea how."` (switching to `wait` in combat) until `practice` succeeds.
- [x] **Hard critical-HP `flee` guardrail & zone-level retreat hint**: `mud_agent.py` and `mud_mcp.py` (`hint_only=False`) enforce `flee` directly without invoking the LLM when `HINT` says `flee`, and `policy.py` emits a back-out/`recall` hint when entering a `zone_cards` zone above `level + 2`.
- [x] **ATM banking & upgrade reflex**: Tracks `gold` and persisted `bank_gold` across `score`/`deposit`/`withdraw`/`balance`, hints `deposit <gold - 100>` when `gold >= 200` at an ATM, and hints `withdraw` → `buy long sword` once `gold + bank_gold >= 821` (791g + 30g reserve).
- [x] **Explore Level 6+ zones**: Mapped `Haon-Dor`, `Miden'Nir`, `The Great Chain Of Naris`, and `Midgaard Sewers` (`485` total rooms), classified 7+ NPCs with 0 peaceful kills, reached **Level 7** (`Agy the Veteran`, `67,697` XP, `1,462g` total), and practiced `bandage` (`poor`) at `The Guild Of Swordsmen`.
- [x] **Tighten `MemoryStore` migration rule** (`agy-opus-2026-12-19.md` #2 — drops only malformed room keys without `]` instead of wiping all rooms).
- [x] **State-populating kickoff** (from `mudplayersolo`): `_kickoff_state()` runs `score` + `inventory` on `mud_connect` to populate `level`/`max_hp`/`max_mv`/`position`/`food_status`/`water_status` while preserving the opening room description.
- [x] **Per-step `gameplay.jsonl` trace** (from `mudplayersolo`): `MudSession.log_gameplay_step()` appends structured `{ts, version, step, goal, room, room_after, hint, cmd, thought, hp, mv, output}` JSONL to `runs/gameplay.jsonl` on every autopilot turn.
- [x] **Webapp `live.log` manual override** (replaces TTY override): Input bar under `live.log` in `agent-py/dashboard.py` posts to `POST /api/override` → `runs/override.queue`, popped FIFO by `MudSession.autopilot()` before hints/LLM.
- [x] **Consolidate docs layout** (`docs/README.md` — migrated `decisions.md` to `docs/decisions/0001..0003` and added `docs/reviews/README.md` status tracker).

</details>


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
