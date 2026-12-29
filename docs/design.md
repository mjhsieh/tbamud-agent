# Harness Design

High-level map of how the Python agent turns a small local model (Ollama `gemma4:e2b-mlx` by default, or `apfel` CLI via `--apfel-cli`) into a reliable tbaMUD player. Operational state lives in [`handoff.md`](handoff.md); decisions are recorded in [`decisions/`](decisions/).

## Goals & boundaries

- **Deterministic shell, model intent**: the harness owns parsing, memory,
  navigation, safety, and command validity; the LLM proposes one action per
  turn from a compact prompt.
- **Small-context friendly**: one prioritized `HINT`, short `EXITS:`/`ZONE:`
  lines, and the latest room/error output instead of a long transcript.
- **Persistent world model**: room graph, exits/neighbors, failures, edge
  metadata, NPC roles, zone cards, snippets, and runs survive reconnects in
  `memory_<name>.json`.
- **Single engine, two entry points**: both the MCP autopilot
  (`agent-py/mud_mcp.py` → `MudSession.autopilot()`) and the CLI
  (`agent-py/mud_agent.py`) share the same guard pipeline and `MudSession`
  behavior.

## Turn loop

1. **Observe**: read the server turn from `TelnetClient`, strip Telnet `IAC`
   and ANSI, and update `MudSession.last_output` / `last_raw_output`.
   When the output contains a parsed room block, update `last_room_output`.
2. **Update state**: sync HP/MV/XP/gold/level from `score`/combat text, needs
   (hunger/thirst), light, position, inventory (`bag_items`), and room graph
   (`MemoryStore.ensure_room`, `record_move`, `record_failure`,
   `record_edge_meta`).
3. **Compute deterministic hint**: `prioritized_hint()` (`mud_lib/policy.py`) + `DEFAULT_SKILLS` (`mud_lib/skills.py`) pick the single next action in priority order — survival/recovery (`flee`, `0 HP` stunned wait, no-exits `recall`), light/toggles/post-death rebuild, combat, NPC inspection, gear/shop/inventory cleanup, unexplored exits, mapped path (`find_path`), zone travel, then a local known-exit fallback. Outputs a `HINT:` line and, for guardrailed verbs (`resolve_guardrail_command()` in `mud_lib/guards.py`), the harness executes the hint directly.
4. **Ask the model (when needed)**: `build_apfel_prompt()` (`mud_lib/prompt.py`) sends goal, compact `STATE:`, `EXITS:`, `ZONE:`, `EQ:`/`BAG:` (when `rich_context=True`), `HINT:`, `AVOID:`, optional `EXAMPLES:` (`_STATIC_SYNTAX_EXAMPLES` + `FewShotIndex`), `LESSONS:`, `ROOM_CONTEXT (unchanged):`, `LAST_ERROR:`, `RECENT:`, and `SERVER:`. Queries Ollama `/api/chat` (`gemma4:e2b-mlx`, `think=false`, `format=schema`, `num_ctx=8192`) or `apfel --schema` and returns `{thought, command, note}`.
5. **Deterministic command boundary** (`mud_lib/guards.py`, in order):
   - `translate_llm_command()` — natural-language aliases → tbaMUD commands
     (currently `talk <npc>` → `look <npc>`).
   - `guard_teleporter_command()` — block `recall`/`teleport` unless carrying
     `the teleporter`.
   - `guard_invalid_command()` — block malformed/unsupported actions and
     protected-NPC attacks (with zone-aware protection).
   - `guard_invalid_move()` — replace bare movement directions absent from the
     current room's mapped exits with a valid exit/hint.
   - `guard_unneeded_consumption()` — block eating/drinking when not hungry or
     thirsty.
6. **Act & record**: send the final command, log `live.log` and a per-step
   `gameplay.jsonl` record (hint, command, thought, stats, output), and update
   memory on the response.

## World model

- **Rooms**: keyed by `title | first description [exits]`; store `exits`,
  asymmetric `neighbors`, `failed` actions, `edge_meta`
  (`requires`, `locked`, `last_verified`), and snippets.
- **Pathing**: BFS in `MemoryStore.find_path()` skips failed/blocked edges and
  can honor edge requirements (teleporter/keys). `goto <room>` executes the
  path mechanically with door/lock handling and stamina checks.
- **Zones**: `zone_cards` describe level bands and hazards, drive
  safe-zone/recommendation hints, and scope NPC protection
  (e.g. mercenaries are protected inside Midgaard).
- **NPC roles**: `look <npc>` + the role classifier (`monster` / `peaceful` /
  `vendor` / `guard`, plus alignment) are cached in memory;
  `mob_consider` tracks safe/unsafe combatants.
- **Skills**: `mud_lib/skills.py` + declarative `skills/*.json` recipes cover
  scripted behaviors (e.g. teleporter pickup, shop transactions) with
  preconditions such as `forbids_attr`:
  - **`agent-py/skills/*.json` (declarative data & recipes):** Static world tables (`world_config.json`: protected items, shop vendors, edible keywords, hunt targets) and simple condition→hint triggers (`room_contains`, `text_contains`, `requires_attr`, `forbids_attr`, `or_attr`) that need no math, iteration, or dynamic `<kw>` selection.
  - **`agent-py/mud_lib/skills.py` (procedural Python skills):** Behaviors requiring numeric/dict comparisons (`avg_dmg`, `ac_apply`, light ranking, gold thresholds), iterating over `bag_items` / `eq_slots` / `identified_items`, or multi-step stateful workflows (`remove` → `wield`/`wear`, `value` → `drop` → `sac`).

## Context preservation

Failed moves return only `"Alas, you cannot go that way..."`, not a room
block. `MudSession.last_room_output` retains the most recent output containing
a room description; when `last_output` lacks `[ Exits: ... ]`, the prompt
includes `ROOM_CONTEXT (unchanged):` next to the error and current hint. This
keeps the model grounded on the real exits without spending an extra `look`
turn.

## Runtime & reload boundary

- The MCP server is a thin stdio JSON-RPC transport over `MudSession`.
- Hot reload on file mtime covers `mud_lib/llm.py`, `mud_lib/advisor.py`, `mud_lib/skills.py`, `agent-py/skills/*.json`, `mud_lib/guards.py`, `mud_lib/prompt.py`, and `mud_lib/policy.py`.
- Edits to `session*.py`, `memory.py`, `parser.py`, `fewshot.py`, or `mud_mcp.py` require restarting the MCP server process (kill the `mud_mcp.py` child; it respawns on the next tool call).

## Known follow-ups

- Goal-driven CLI / natural-language goal parsing, and standalone interactive web MUD client mode in `dashboard.py` — tracked in [`plan.md`](plan.md).
