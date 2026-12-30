# Plan / Backlog

Single TODO list. **Open items first**; completed work is collapsed at the bottom.

## Open

### Next Up
- [x] **Step 2 — `gemma4:e2b-mlx` goal-aware prompting & routing** (`mud_lib/goals.py`, `mud_lib/prompt.py`, `mud_lib/policy.py`, `mud_lib/session.py`, `mud_lib/advisor.py`, `eval_apfel.py`):
  - [x] **2.1. Reachable target resolver (`mud_lib/goals.py`):** Added `resolve_goal_targets(spec, session)` and `format_goal_spec(spec, session)` using `MemoryStore.find_path(..., satisfied_reqs=...)`.
  - [x] **2.2. Prompt `GOAL_SPEC:` context (`mud_lib/prompt.py`):** Rendered `GOAL_SPEC:` in `build_apfel_prompt()` (mode, target zone/room/item, gold, and reachable `goto` candidates).
  - [x] **2.3. Soften random `Leave room` hints (`mud_lib/policy.py`, `mud_lib/session.py`):** Passed `goal` / `current_goal` into `prioritized_hint()`, suppressing lowest-priority random `Leave room` / generic `_HUNT_TARGETS` wandering when `GoalSpec` has reachable targets or is inside a shop.
  - [x] **2.4. Advisor + `eval_apfel.py` benchmark + unit tests:** Included `GOAL_SPEC:` in `build_advisor_prompt()`, added goal-following cases to `eval_apfel.py`, and verified `unittest` (`137/137`) + `eval_apfel.py` on `gemma4:e2b-mlx`.

### Future / Nice-to-Have
- [ ] **Goal-driven CLI & natural-language goal parsing** (`mud_lib/goals.py`, `mud_lib/prompt.py`, `mud_lib/policy.py`, `mud_lib/advisor.py`, `mud_agent.py`):
  - [x] **Step 1 — Deterministic `GoalSpec` parser** (`mud_lib/goals.py`, `skills/world_config.json`, `test_goals.py`, `854255f`): Parse natural-language goals into `GoalSpec(raw, mode, target_zone, target_room, target_item)` using `goal_aliases`, `zone_cards`, mapped room titles, and action keywords (`bank`/`recover`/`shop`/`gear`/`hunt`/`explore`/`goto`).
  - [x] **Step 2 — `gemma4:e2b-mlx` goal-aware prompting & routing** (completed in `Next Up` above).
  - [ ] **Step 3 — Cached LLM fallback for ambiguous goals** (`mud_lib/goals.py`, `mud_lib/llm.py`): Only when `parse_goal()` returns `mode == "unknown"`, ask `gemma4:e2b-mlx` once per goal string (with known zone/shop names) to classify `{mode, target_zone, target_item}` and cache it.
  - [ ] **Step 4 — Interactive Goal REPL / CLI** (`mud_agent.py --repl` or `mud_cli.py`): Optional interactive prompt to issue new goals and run N turns per goal without reconnecting.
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

## Done

Archived in [`plan_archive.md`](plan_archive.md).
