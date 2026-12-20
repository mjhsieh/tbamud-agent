# Session Handoff

**Workspace**: `~/Repos/MUD` (start new `agy` session from `cd ~/Repos/MUD`)

## Current State
- **MUD Server (`server/`)**: Docker image `tbamud:latest` running container `tbamud` on `127.0.0.1:4000` (tbaMUD compiled from source on `debian:bookworm-slim` ARM64).
- **Shared Library (`agent-py/mud_lib/`)**: `telnet.py` (`TelnetClient`, split-`IAC` stripping, EOF `ConnectionError`, fail-fast `login_tbamud`), `parser.py` (`parse_room`, `is_in_combat`, `parse_score_stats`, `parse_zones`), `memory.py` (`MemoryStore`, `ttl_hours=0.0`, atomic `save()` + `.bak` fallback, BFS `find_path`, `mob_consider`, `mob_yield`, `recommend_zone`), `llm.py` (`ask_apfel_cli`, `ask_openai`, `sanitize_for_apfel`), `policy.py` (hot-reloaded hints, guard/vendor protection, `sac corpse`, `LAST_ERROR`, rest hysteresis).
- **MUD MCP Server (`agent-py/mud_mcp.py` + `agent-py/apfel_action_schema.json`)**: Stdlib-only `stdio` JSON-RPC 2.0 MCP server over `MudSession`, appending a version- and size-rotated live transcript to `agent-py/runs/live.log` (`tail -F`), with mtime-based hot reload for `mud_lib/llm.py` and `mud_lib/policy.py`.
  - Tools: `mud_connect` (restricted to `REPO_ROOT`, optional `password` defaulting to `TBAMUD_PASSWORD`), `mud_act` (supports `wait`, `goto <room>`, `recover` with canteen-first thirst & sleep/wait/score hysteresis), `mud_map`, `mud_autopilot` (`HINT` adherence logging, `Stats:` delta summary, optional `hint_only: true`, conditional `PERSONALITY`, `EXITS`/`Food`/`LAST_ERROR` context), and `mud_disconnect`.
  - Registered globally in `~/.gemini/config/mcp_config.json` as `tbamud`, with repo-scoped preferences in `GEMINI.md`.
- **Dashboard (`agent-py/dashboard.py`)**: Stdlib local web UI (`http://127.0.0.1:8787`) polling every `1.5s` with interactive 2D room map (pan/zoom/`z` layers/landmarks/current room), color-coded `live.log`, `Monsters`, and `Score` tabs.
- **CLI Runner (`agent-py/mud_agent.py`)**: Thin runner over `MudSession` supporting `--policy llm | random | script`, `--apfel-cli`, `--api-url`/`--model`/`--api-key`, and `agent-py/runs/summaries.jsonl` telemetry (`login_ok`, `error`).
- **Tests & Offline Eval**: `agent-py/test_mud_harness.py` (`40/40` passing) and `agent-py/eval_apfel.py` (12-case eval with `--baseline-only`, `--blind`, and `--api-url`).
- **Character Progress (`Agy`)**: **Level 6** (`Agy the Warrior`, `68/80 HP`, `100M`, `48/94 MV`, `32,469` exp, `294` gold, **`a long sword`** wielded, **`kick (good)`**, `5` practice sessions left, **`208` rooms** mapped in `agent-py/memory_agy.json`, `autodoor`/`autokey`/`autoloot`/`autogold` enabled, at `The Tournament And Practice Yard [d,n]`).

## Key Learnings
- Small local models (`apple-foundationmodel` ~3B, `lfm2-8b-a1b` ~1B active) score `10–11/12` when guided by a single prioritized `HINT` + `thought`-first schema, but drop to `3/12` on `--blind` (no hints).
- The winning architecture is **MCP + deterministic reflex macros (`goto`, `recover`, `unexplored_exits`) + frontier model (`agy`)**, using `apfel` only for cheap tactical sub-loops (and `hint_only: true` when you want deterministic speed).
- Enabling tbaMUD's built-in `toggle autodoor`, `autokey`, `autoloot`, and `autogold` offloads door/looting mechanics to the server itself.

## Completed From `docs/antigravity-opus-review.md`
- [x] #1 Named volume `tbamud-lib:/opt/tbamud/lib` and `127.0.0.1:4000:4000` bind in `server/compose.yaml`.
- [x] #2 `ttl_hours=0.0` default (in `MemoryStore`, `MudSession.connect`, and MCP `handle_tool_call`) + atomic `save()` with `.bak` fallback.
- [x] #3 `_goto_target()` arrival gating in `recover()` + explicit unmapped-target flags.
- [x] #4 `HINT:` logging, adherence metric, and `hint_only: true` mode in `mud_autopilot` (verified `100%` live).
- [x] #6 Immediate `ConnectionError` on Telnet EOF and clean `self.client = None` reset in `MudSession.act`.
- [x] #7/#8/#9/#10 Guardrail triggers in `docs/learnings.md`, `sanitize=True/False`, `llm.py`/`policy.py` split with hot reload, `TBAMUD_PASSWORD`, `initialize` version negotiation, root `README.md`, and `handoff.md` refresh.

## Remaining / Next Session Goals
1. **Hierarchical World Knowledge (RAG-style, 3 tiers)**:
   - **Tier 0 (Zone cards):** Add a compact `zone_cards` structure (zone name, level range, entry route, services like `Bakery`/`Weapon Shop`/`Guild`, global hazards like *East Gate locks at night* or *cityguards assist citizens*).
   - **Tier 1 (Room graph):** Already in `memory_agy.json`; keep BFS `goto` + `EXITS:` retrieval deterministic.
   - **Tier 2 (Entity / sign / NPC snippets):** Record `read sign`/board text and NPC trigger facts keyed by room/keyword, and inject *only* the matching 1–2 lines into `policy.py` prompts.
   - **World digest export:** Script to generate a readable Markdown world guide from `memory_agy.json` + zone cards (for demo/storytelling, outside `apfel`'s prompt).
2. **Inventory, Vendor & NPC Rules**:
   - Protected item whitelist (`teleporter`, `canteen`, `danish`, `potato`, `torch`, `lantern`).
   - Full-bag handler: when `"you can't carry that many items"` appears, visit a shop, `value` unprotected items, `sell` if `> 0`, `junk` if `0`.
   - Vendor rule: `list` → enforce food gold reserve (e.g. `30g`) + confirm before spending `>50%` gold.
   - NPC interaction cues: trigger `practice` on level-up (and `ask`/`say` only on quest/dialogue cues rather than random chatter).
3. **Structural mob/object classification (#5)**: Inspect tbaMUD's ANSI codes in `src/act.informative.c` (`color` is already `on`) and classify NPCs vs. floor objects before stripping ANSI.
4. **Missed items recovered from earlier docs/reviews**:
   - **Pin tbaMUD commit/tag in `server/Dockerfile`** (`antigravity-opus-review.md` #1 — currently `git clone --depth 1` unpinned `HEAD`).
   - **Tighten `MemoryStore` migration rule** (`antigravity-opus-review.md` #2 — currently wipes *all* rooms if a single key has exits without ending in `]`).
   - **Add replay tests** (`opencode-deepseek-review.md` #10 — `login_tbamud`, `read_turn` debounce loop, multi-step `goto`/door failure).
   - **Consolidate docs layout** (`docs/README.md` & `antigravity-opus-review.md` #10 — move reviews into `docs/reviews/` with open/fixed status per finding; migrate flat docs to `docs/decisions/`).
5. **Gameplay**: Explore Level 6+ zones (`Miden'Nir` `4-10`, `River Island Of Minos` `4-25`, or deeper into `Haon Dor` / `The Great Chain Of Naris`).
