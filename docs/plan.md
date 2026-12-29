# Plan / Backlog

Single TODO list. **Open items first**; completed work is collapsed at the bottom.

## Open

### Next Up
- [ ] **GitHub Pre-Push Hygiene** (`.gitignore`, `README.md`, `docs/handoff.md`):
  - [x] **1. Harden `.gitignore`:** Add `.env`, `.env.*`, `*.log`, `*.jsonl`, and `*.pid` so stray logs or env files never get staged.
  - [x] **2. Clean hardcoded local paths:** Replace `~/Repos/MUD` in `README.md` and `docs/handoff.md` with `~/Repos/MUD`, and scrub `~` from git history via `git filter-branch`.
  - [x] **3. Final pre-push verification:** Run `git status`, `git log -S` username check (0 matches), and `python3 -m unittest discover -s agent-py -p "test_*.py" -q`.
  - [ ] **4. Configure `origin` & dry-run push:** `git remote add origin <url>` → `git push --dry-run -u origin main` → `git push -u origin main`.

### Future / Nice-to-Have
- [ ] **Goal-driven CLI & natural-language goal parsing** (`mud_lib/goals.py`, `mud_lib/prompt.py`, `mud_lib/policy.py`, `mud_lib/advisor.py`, `mud_agent.py`):
  - [x] **Step 1 — Deterministic `GoalSpec` parser** (`mud_lib/goals.py`, `skills/world_config.json`, `test_goals.py`, `854255f`): Parse natural-language goals into `GoalSpec(raw, mode, target_zone, target_room, target_item)` using `goal_aliases`, `zone_cards`, mapped room titles, and action keywords (`bank`/`recover`/`shop`/`gear`/`hunt`/`explore`/`goto`).
  - [ ] **Step 2 — `gemma4:e2b-mlx` goal-aware prompting & routing** (`mud_lib/prompt.py`, `mud_lib/policy.py`, `mud_lib/advisor.py`, `eval_apfel.py`):
    - Render a compact `GOAL_SPEC:` line in `build_apfel_prompt()` (mode, resolved `target_zone`/`target_room`/`target_item`, and reachable shop/zone `goto` candidates) so `gemma4:e2b-mlx` chooses tactical actions (`goto`, `list`, `buy`, `hunt`) using its own reasoning rather than hardcoding all behavior in `prioritized_hint()`.
    - In `prioritized_hint()`, keep safety/combat/recovery/cleanup guardrails first, but suppress random lowest-priority `Leave room` / generic `_HUNT_TARGETS` wandering when `GoalSpec` points to a specific zone/room/shop.
    - Include `GOAL_SPEC` in `build_advisor_prompt()` and add goal-following cases to `eval_apfel.py` to benchmark `gemma4:e2b-mlx`.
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
