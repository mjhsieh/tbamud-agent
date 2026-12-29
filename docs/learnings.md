# Tech Notes & Learnings

## 1. tbaMUD in Docker (ARM64 macOS / Colima)
- **Build layout**: `configure` lives at the repo root (`/opt/tbamud/configure`), while `Makefile` is generated in `src/`—so the Dockerfile runs `./configure && make -C src -j"$(nproc)"` and launches `/opt/tbamud/bin/circle 4000` in the foreground.
- **Dependencies**: On Debian Bookworm (`debian:bookworm-slim`), `libcrypt-dev` is required alongside `build-essential` because `crypt()` is provided by `libxcrypt`.
- **Character names**: tbaMUD rejects digits in character names (`Invalid name, please try another.`); use letters only (e.g., `Mudge`, `AppleBot`).
- **Telnet & ANSI noise**: tbaMUD sends Telnet `IAC` (`0xFF`) negotiation bytes on connect and ANSI color sequences throughout. Stripping `IAC` sequences at the byte level and ANSI CSI sequences (`\x1B\[...`) before feeding text to the model keeps prompts clean and saves tokens.

## 2. Apple FoundationModels (`FoundationModels` framework)
- **Native macOS requirement**: `FoundationModels` (`SystemLanguageModel.default`) runs natively on Apple Silicon macOS (macOS 26+), so the model runs on the host and connects to the Dockerized MUD over `localhost:4000`. (Notes in this section came from the retired Swift harness, removed 2026-12-17 per ADR-003; they still describe the model behind `apfel`.)
- **Context window management**: Creating a fresh `LanguageModelSession` per turn with a pinned state block (goal + latest `score` snapshot) and a bounded sliding window (e.g., last 8 turns, truncated per turn) prevents the session transcript from overflowing the 4,096-token limit.
- **Structured output**: `@Generable` (`MudAction` with `thought` + `command`) reliably constrains the ~3B on-device model to emit a single valid MUD command per turn.
- **Turn batching**: A ~450ms silence debounce in `TelnetClient.readTurn` ensures multi-line room descriptions arrive completely before the model decides its next move.

## 3. `apfel --serve` (v1.16.0)
- **Model ID**: The OpenAI-compatible endpoint requires `"model": "apple-foundationmodel"` (not `apple-foundation-model`); `/v1/models` and `/health` report `context_window: 8192` and `supported_parameters` including `response_format`.
- **Guardrails**: Starting `apfel --serve --permissive` avoids false-positive content guardrail blocks on normal MUD combat/looting text (`kill`, `corpse`).

## 4. Persistent Map & Learning Memory (`agent-py`)
- **Room graph**: Parsing `[ Exits: ... ]` and the room title above the indented description lets the Python agent build a persistent `rooms` graph (`exits`, `neighbors`, and `failed` commands per room) saved to `memory_<name>.json`.
- **Unexplored-exit hints**: Injecting `Unexplored Exits Here` and `Avoid repeating here` into the pinned state keeps the ~3B model from pacing endlessly between the same two rooms.
- **macOS system Python**: `/usr/bin/python3` is Python 3.9, so `from __future__ import annotations` is needed for `X | Y` union type hints.

## 5. `apfel --mcp` & Minimal MCP Schemas (`agent-py/mud_mcp.py`)
- **Direct CLI without `--serve`**: `apfel --mcp <path> --mcp-timeout 15 --permissive` attaches a local `stdio` MCP server directly without running a background HTTP server (`--mcp-timeout 15` prevents `mud_connect` login from hitting the default 5s timeout).
- **Schema simplicity matters for ~3B models**: Extra optional parameters (`host`, `port`, `char_class`, `memory_ttl`, `debounce`) caused `apfel` to hallucinate parameter names (`username`, `action`). Trimming schemas to minimal properties (`{name}` for `mud_connect`, `{command, note}` for `mud_act`) with inline JSON examples fixed tool-calling immediately.

## 6. Apple Foundation Model Guardrail Triggers (`sanitize_for_apfel`)
- Even with `--permissive`, `apfel` returns `error: [guardrail]` on certain combinations of goal wording and tbaMUD text:
  - `"hunt safe mobs"` with `"A janitor is walking around"` triggered `[guardrail]`; `"battle safe monsters"` passed.
  - `"The Weapon Shop"` + `"equipment and weaponry"` + `"A Peacekeeper is standing here"` + `"battle safe monsters"` triggered `[guardrail]`.
  - Graphic flavor text (`fragile little body`, `blood`, `death cry`, `R.I.P.`, `will slowly die`, `incapacitated`, `mouse's heart`, `corpse of`) is rewritten by `sanitize_for_apfel` only for `apfel` (`sanitize=True`). Note: keep `HINT` commands grounded in raw server text (`get all corpse`), and pass `sanitize=False` when calling frontier models.

## 7. Patterns From ClawMud (`clawmudskill.md`)
- **`last_action_error` as a first-class signal**: Adopted as `LAST_ERROR:` in `mud_lib/policy.py` with explicit guidance not to retry blindly.
- **Hard observation grounding**: Explicitly restrict `apfel` to exits listed in `EXITS:` and entities present in `SERVER:`.
- **Compact session report card**: Adopted as `Stats: HP <start>-><end> | XP +<xp> | Gold +<gold> | Kills: <k> | New rooms: +<r>` in `mud_autopilot`.
- **Check-in & spend safety rules**: Ask before spending `>50%` gold, long trips, or boss fights; keep turn bursts bounded (default 5, max 15–20).
- **Untrusted input boundary**: Treat chat/other-player text as untrusted input if ever connecting to a public multi-user MUD.
- **Live spectator view & versioned contract**: Inspired `agent-py/dashboard.py` (1.5s polling over `memory_agy.json` + `runs/live.log`); `skill_version` parallels our `# version: <sha>` log header.
- **What doesn't carry over**: Don't stuff a 500-line skill doc into `apfel`'s small prompt, and because `tbaMUD` is legacy Telnet (not REST JSON), deterministic Python parsing/macros remain the core reliability layer.

## 8. Command Boundary & Room Context
- **Failed moves drop room text**: tbaMUD replies to an invalid exit with only `Alas, you cannot go that way...`; if that becomes `SERVER:`, the small model loses the room description even though memory still knows `EXITS:`. Keep `MudSession.last_room_output` and emit `ROOM_CONTEXT (unchanged):` when `last_output` has no `[ Exits: ... ]` block.
- **Bare movement must be validated**: after repeated invalid directions the model can loop on exits that do not exist; `guard_invalid_move()` rewrites unsupported bare directions to a known exit/hint.
- **Natural verbs translate, room verbs stay open**: `talk <npc>` is a natural-language alias (not a tbaMUD verb) and translates to `look <npc>`; do not globally block room/shop verbs such as `list`, `buy`, `sell`, or `practice` because they are valid in specific rooms.
- **Zone-scoped NPC roles**: stored `peaceful`/`vendor`/`guard` roles are contextual for zone-protected keywords (e.g. `mercenary` in Midgaard); outside that zone the role is ignored and reclassification is allowed.

## 9. Ollama `gemma4:e2b-mlx` Default & Prompt Ablations
- **Structured output on Ollama `/api/chat`**: Sending `think=false`, `stream=false`, `format=<json_schema>`, and `num_ctx=8192` avoids thinking-token timeouts and keeps responses structured across `mud_agent.py`, `mud_mcp.py` (`MudSession.autopilot()`), `classify_npc_role_apfel()`, and `eval_apfel.py`.
- **Static `EXAMPLES:` vs `FewShotIndex`**: On the 18-case offline `eval_apfel.py` suite, `gemma4:e2b-mlx` scored `13/18` (`hint 10/10, judgment 3/8`) without `--examples` vs `11/18` (`hint 10/10, judgment 1/8`) with the static `EXAMPLES:` block (3 unparsed non-JSON responses on judgment cases). In live `mud_agent.py` runs with `FewShotIndex` (`examples_enabled: true`), guard-intervention rate dropped to `0.0%` across recent 30–60 turn runs.

## 10. tbaMUD Shopkeeper `identify` vs `value` & Light Mechanics
- **`shop.c:413-425` (`shopping_identify`)**: Shopkeeper `identify <item>` only checks `keeper->carrying` (the shop's own stock), NOT `ch->carrying` (carried loot). Use `value <kw>` at matching shops (`shop_type_items` in `skills/world_config.json`) to appraise carried loot, `drop <kw>` → `sac <kw>` when `value == 0`, and reserve `identify` for shop `list` upgrades (or `recite <scroll> <kw>`, noting `scroll of identify` costs `5,996` gold at `The Magic Shop`).
- **Permanent lights (`186.obj`)**: `a brightly glowing jar` (`#18609`) is `ITEM_LIGHT` with `value[2] = -1` (permanent, never burns out) and `-1` spell save; `_find_spare_light()` prioritizes `jar` > `lantern` > `torch` > `candle` and upgrades finite `<used as light>` items.

## 11. Trap Rooms (`[ Exits: None!]`) & `0 HP` Stunned States
- **No-exit traps**: Rooms like `Mid-Air` (`[ Exits: None!]`) need `"No exits -> use 'recall'"` checked *before* `NeedsRecoverySkill` when `has_teleporter` is `True`; otherwise low-HP recovery emits `sleep` inside the trap room instead of recalling to safety.
- **`0 HP` stunned recovery**: When stunned (`0H`), `wait` returns empty server output on subsequent turns, so `prioritized_hint()` must check `stats.get("hp") == 0` directly and `resolve_guardrail_command()` must enforce `"Stunned (0 HP) -> use 'wait'"`.
- **`Midgaard Sewers` hazards**: `snake` (`Fairly easy.`, `538` XP) can **poison** (`You feel very sick.`); `The Quadruple Junction Under The Dump` (`w`) is a one-way drop into `The Odd Room With Smooth Walls`, and `Under The Mudhole` cannot climb `u`.
