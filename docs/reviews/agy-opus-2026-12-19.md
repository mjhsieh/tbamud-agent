# Project Review — 2026-12-19 (Antigravity / Claude Opus)

Scope: everything at `a5d1430` plus the uncommitted `sanitize_for_apfel` change. I
read the code, ran the tests (`29/29` pass in 0.44 s), and checked the live logs
(`agent-py/runs/live.log*`, `summaries.jsonl`) and `memory_agy.json`. I tried not to
repeat findings already fixed from the three earlier reviews.

## Verdict

The project is in good shape for an experiment like this. It's small (~2k LOC),
uses only the standard library, has tests, and the docs are unusually honest (the
`--blind` 3/12 result is written down instead of hidden). The main architectural
call, a frontier model driving through MCP with deterministic macros and `apfel`
handling cheap sub-loops, is correct, and the decision log records it well.

The biggest risks now are about **state durability**, not cleverness. The character
and the map can both be lost silently. Next is a **measurement gap**: the offline
eval says 11/12, but live logs show `apfel` ignoring the HINT quite often, and the
logs can't tell you how often.

## What is working

- **Clean layering**: `mud_lib` (telnet / parser / memory) has no LLM concerns, and
  `MudSession` is the single engine behind both MCP and the CLI. The earlier
  "two divergent engines" problem is fixed.
- **Deterministic login, `goto`, auto-door, and `recover` macros** cut down the
  number of decisions any model has to make. This is the right lever.
- **Telnet layer**: split-`IAC` state machine, silence-debounced reads, and
  fail-fast on a wrong password.
- **Observability**: `live.log` with a version header, rotation on code change or
  size, and `summaries.jsonl` telemetry including `login_ok`/`error`.
- **Baselines**: `--policy random|script` and `eval_apfel.py --blind/--api-url`
  give you real comparison points.
- **Using server features** (`autodoor`, `autoloot`, `autogold`) instead of
  rebuilding them client-side.

## Findings

### 1. [High] Character data isn't persisted outside the container

`server/compose.yaml` mounts no volume. tbaMUD keeps players and world state under
`/opt/tbamud/lib` (`plrfiles/`, `plrobjs/`, `etc/`), which sits in the container's
writable layer. Any `docker compose down`, `--force-recreate`, or image rebuild
deletes **Agy (L4, 8186 exp, 512 gold)**. The Dockerfile also clones tbaMUD
`HEAD` unpinned, so a rebuild may produce a different world.

**Fix**: add a named volume for `/opt/tbamud/lib` (seed it from the image on first
run), and pin the clone to a commit or tag.

Related: `ports: "4000:4000"` binds to all interfaces, while `handoff.md` says
`127.0.0.1:4000`. With a hardcoded `pass1234`, use `"127.0.0.1:4000:4000"`.

### 2. [High] The 24 h TTL is erasing the map

`MemoryStore` prunes rooms whose `updated_at` is older than `ttl_hours` (default
24, also the default in `mud_connect`). `updated_at` only refreshes when you visit
a room, so any room you haven't walked through in a day disappears, and its
neighbor edges go with it.

Evidence: `handoff.md` says **119 rooms**, but `memory_agy.json` now has **53**,
and its oldest entry is only ~2.7 h old. Everything from the Dec 17 sessions is
gone. tbaMUD's world is static, so a TTL on rooms costs you a lot and gains
nothing. It also undercuts `goto`/`recover`, which depend on the Bakery, Temple
Square, and General Store staying mapped.

**Fix**: default `ttl_hours=0` for rooms. Keep a TTL, if you want one, only for
`notes`.

Also fragile in the same constructor:
- The migration rule wipes **all** rooms if even one key has exits but doesn't
  end in `]`.
- `save()` writes non-atomically on every command. A crash mid-write gives a
  `JSONDecodeError` on the next load, which is swallowed. The store starts empty
  and then overwrites the file on the next `save()`.

**Fix**: write to `path.tmp` and `os.replace()`, and keep a `.bak`.

### 3. [High] `recover()` acts without checking where it ended up

This is already a TODO in the code and in `handoff.md`. I agree it's next, and I'd
widen it:

- `goto()` returns a string and never raises. `recover()` ignores the result and
  sends `drink fountain` / `buy 2 danish` / `buy torch` wherever the walk stopped
  (a closed door, combat, a missing room). With finding 2, "missing room" is now
  the common case.
- Hunger always tries `eat danish` first, even when `food_status == "none"`.
- **Fix**: have `goto()` return a `(ok: bool, text)` pair (or check
  `current_room` against the target). Only buy, drink, or eat on arrival. Pick the
  food item from an `inventory` parse.

The live log shows the symptom: autopilot alternates `recover` → `w` →
`recover` → `n` while hungry. `recover` doesn't fix hunger, the room count changes
so `_recovery_blocked()` resets, and the hint fires again. Using the room count as
a "nothing changed" proxy is clever but brittle. Prefer an explicit
"recover failed because the Bakery is unmapped" flag that clears when a room
matching `Bakery` is added to the map.

### 4. [Medium] Offline eval and live behaviour disagree, and the logs can't measure it

`eval_apfel.py` scores 11/12 with a HINT present. Live autopilot thoughts show
frequent deviation, for example:

- `HINT suggests considering the rooster … Command should be west`
- `HINT suggests considering corn … I'll explore south`
- `HINT suggests waiting, but combat is over … cmd='e'`

The `thought` field often argues against the HINT and then picks something else.

The prompt and HINT aren't written to `live.log` (only `cmd` and `thought`), so
HINT adherence can't be computed from logs.

**Suggestions**:
- Log `HINT:` per autopilot turn, then report the adherence rate in the
  `AUTOPILOT END` line.
- Take the logical step the data points to: **if a HINT exists, execute it
  directly** and only call `apfel` when `HINT is None`. Today the model mostly acts
  as a noisy relay for a rules engine. Running hint-only as a fourth `--policy`
  would show whether `apfel` adds anything over the rules.

### 5. [Medium] Unknown-NPC detection still picks up objects

`_unknown_npc_keyword` treats any `"... is here"` line as a mob. Thoughts cite
HINTs to `consider corn` and `consider boulder`. I can't confirm this because
prompts aren't logged (see finding 4), but `"A small pile of cracked corn is
here."` would match.

Rather than growing `skip_words` forever, use the fact that tbaMUD colours mobs
and objects differently once `color` is set to `complete`. Classify lines
**before** `ANSI_RE` strips the codes. That gives a structural signal in place of
a vocabulary list.

### 6. [Medium] A dead socket isn't detected

In `TelnetClient.read_turn`, `recv()` returning `b""` (peer closed) only `break`s
the inner loop. The outer loop keeps polling until `max_wait`, returns `""`, and
the session still believes it's connected. If the container restarts mid-session,
every later `mud_act` returns an empty turn instead of an error.

**Fix**: raise `ConnectionError`, or set a `closed` flag and have `act()` raise
`Not connected`.

### 7. [Low] The uncommitted `sanitize_for_apfel` change

This is a reasonable workaround for the on-device model's safety guardrails
reacting to tbaMUD's gore text, and it has a test.

**Notes**:
- Write the motivation in `learnings.md` (which strings triggered refusals or
  odd output). Otherwise the rule table looks arbitrary later.
- It rewrites `"the corpse of"` → `"the remains of"` in SERVER text, while
  HINTs still say `get all corpse`. That's harmless today because HINTs come from
  the raw text, but if the model ever reads targets from SERVER it will try
  `get all remains`.
- The rules run on every prompt, including frontier-model paths via `ask_openai`
  in `mud_agent.py`. Consider applying them only for `apfel`.

### 8. [Low] `mud_mcp.py` holds too much (977 lines)

It mixes the JSON-RPC transport, `MudSession`, the hint policy (~150 lines of
priority rules), two LLM clients, and the sanitizer. `mud_agent.py` and the tests
call the private `_build_apfel_prompt`.

**Suggested split**: `mud_lib/session.py`, `mud_lib/policy.py` (hints and
prompt), `mud_lib/llm.py` (`ask_apfel_cli`, `ask_openai`), leaving `mud_mcp.py` as
a ~150-line transport. This makes the policy unit-testable without a session, and
makes finding 4's hint-only policy trivial to add.

### 9. [Low] MCP details

- `mud_autopilot` can block for up to 15 × (apfel ~3 s + read ~1–4.5 s) ≈ 1–2
  minutes on one synchronous stdio request. Some MCP clients time out sooner.
  Consider a lower default cap or sending progress notifications.
- `initialize` echoes whatever `protocolVersion` the client sends instead of
  negotiating down to `SUPPORTED_PROTOCOL_VERSION`.
- The default password is in the public tool schema (`"default: pass1234"`). It's
  fine for a local toy, but read it from an env var so it isn't in tool
  descriptions sent to remote models.

### 10. [Low] Docs drift

- `handoff.md` says `24/24` tests; it's now `29`. "Next Session Goals" has two
  items numbered `2.`. The room count (119) is stale (see finding 2).
- There are now four review docs (`review.md` plus this one and two `*-review.md`)
  with overlapping, partly resolved findings. Consider one `docs/reviews/`
  folder, with a status line per finding (open / fixed in `<sha>`) so later
  readers don't re-triage fixed items.
- There's still no root `README.md`. A 15-line quickstart (`docker compose up`,
  the MCP config snippet, `tail -f agent-py/runs/live.log`) would cover it.

## Suggested sequence

1. Add a compose volume for `/opt/tbamud/lib`, bind to `127.0.0.1`, and pin the
   tbaMUD commit. *(Protects Agy.)*
2. Set the room TTL to 0 and make `save()` atomic. *(Protects the map.)*
3. Make `goto` return success and gate `recover` actions on arrival (the existing
   TODO), and replace the room-count proxy.
4. Raise on socket EOF.
5. Log the HINT per autopilot turn, measure live adherence, and try a hint-only
   policy as a baseline.
6. Commit the sanitizer with a `learnings.md` entry, then do the `mud_mcp.py` split
   and the docs cleanup.
