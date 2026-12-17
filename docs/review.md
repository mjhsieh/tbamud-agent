# Project Review (2026-12-17, Claude Opus)

A quick review of `agent-py/mud_mcp.py` and the parts of `agent-py/mud_agent.py` it imports, plus a note on why `apfel` underperformed.

## Overall
The project works well as a way to learn harness design. Its architecture is good:
- A thin `stdio` MCP server on top of a reusable Telnet + memory library.
- A live `runs/live.log` you can follow with `tail -f`.
- A frontier model (`agy`) that plans and calls tools, with `apfel` handling short tactical runs.

The git history also works as a design journal: each fix came with a written learning.

### What's working
- **Each layer has a clear job.** `mud_act` changes the game, `mud_map` only reads, `goto` and `recover` are skills driven by code, and `mud_autopilot` hands turns to `apfel`.
- **The memory came from real play.** BFS paths, pruning one-way exits, and adding the first description line to room keys all fixed bugs seen in live sessions.
- **The tool schemas are small.** Cutting `mud_connect` and `mud_act` down to the fewest parameters is why `apfel --mcp` works at all.

## Bugs (fix first)
1. **Skipping 0-XP mobs never triggers.** When a kill gives little XP, tbaMUD prints `"You receive one lousy experience point."`, which the XP regex in `MudSession.act` doesn't match. So `record_mob_xp(mob, 0)` never runs.
2. **The skip list and the safe-mob hints use different names.** `mob_xp` stores names from the kill message (`creepy crawler`), but `_combat_hints` matches phrases from the room description (`creepy little crawling thing`). A mob on the skip list can still be suggested as a target.
3. **Unrelated text gets misread.** `read_turn` collects everything the server sends: mobs arriving, other players talking, rounds of a fight. Some markers are too broad (`"you try to"`, `"you hit"` in `COMBAT_MARKERS`, and `"Huh!"` in `FAILURE_MARKERS`). They can stop `goto` for no reason or delete a valid map edge.
4. **The out-of-food check in `recover` is too loose.** It treats any reply containing `"what"` as "no food". Match `"You don't seem to have"` instead.
5. **`goto` moves the character before it knows it can succeed.** When there's no path, it runs `recall` first and only then reports failure.

## Design concerns
- **Hardcoded game knowledge has crept back in.** `_recovery_hint` hardcodes Midgaard directions and `_combat_hints` hardcodes mob descriptions. That goes against the "keep it in memory, not hardcoded" principle. Fixes:
  - Build the recovery hint from the first step of `find_path(current, "Temple Square")`.
  - Build safe-mob hints from stored `consider` results.
- **`mud_agent.py` does two jobs.** It's both the shared library and the old CLI agent. Split it into a small package (telnet, parsing, memory) with two thin frontends.
- **There are no tests.** So far everything was checked with one-off `python -c` snippets. Recorded output in `live.log` is free test data for `parse_room`, `is_in_combat`, the XP regex and `_sync_needs_from_text`.
- **Smaller issues:**
  - `mud_autopilot` can block for up to 15 turns × 30s, which may exceed the client's tool timeout.
  - `live.log` keeps growing with no rotation.
  - Passing `personality` changes it for all later `mud_autopilot` calls, not just the current one.
  - The `REPO_ROOT` check looks at the server process's working directory. It prevents accidents but isn't a real security boundary.

## Should `apfel` have been smarter?
Partly. Each individual decision is within reach of a ~3B model: answering `R.I.P.` with `get all corpse` is simple pattern matching. But the harness made its job harder than it needed to be.

**Where the model fell short**
- **It drifts across turns.** It copied commands from `RECENT` (`eat danish` ×3, bumping into a closed door ×2).
- **It was overly cautious.** It walked past safe mobs ("avoid unnecessary conflict") even when the goal said to hunt.
- **This fits its intended use.** Apple positions its on-device model for summarising, extracting and short text tasks, not multi-step planning, and its context window is small.

**Where the harness made it worse**
1. **The schema makes it choose before it reasons.** `apfel_action_schema.json` orders the fields `command`, `thought`, `note`. Constrained generation fills fields in that order, so the model commits to a command first and writes the "thought" afterwards to justify it. A logged example: thought "Hunger satisfied, proceed toward suggested path", command `eat danish`. **Moving `thought` first is a one-line fix and probably the biggest single improvement available.**
2. **The prompt asks it to follow a long rule list.** It has 10–12 ordered rules plus up to 8 labelled hint fields that can conflict (`NEXT_HINT`, `SAFE_MOB_HINT`, `AVOID`, `SKIP_MOBS`, …). Following long rule lists accurately is where small models are weakest.
3. **Every turn starts from scratch.** Each call is a one-shot CLI run with only 2 lines of recent history, so the model doesn't know what it was in the middle of.
4. **Some of the state it received was wrong.** Earlier bugs in `Needs`, `AVOID` and room keys meant a correct choice could look like a mistake.

**What we should actually measure:** the prompt is basically an if/else table, and plain Python will always beat an LLM at running a decision table. The real question is whether `apfel` **beats a simple scripted policy**, especially on text we didn't anticipate.

## Recommended next steps
1. **Reorder the schema** so `thought` comes before `command` and `note`.
2. **Build an `apfel` eval set:**
   - Pull 20–50 game states from `live.log` (corpse present, closed door, hungry, mid-combat, safe mob, …).
   - Write down the correct action for each one.
   - Score `ask_apfel_cli` over the set: about 2s per case, no server needed.
   - Run it before and after each prompt or schema change, and compare against a scripted baseline.
3. **Fix bugs 1–4** and add replay tests built from `live.log` output.
4. **Simplify the prompt.** Give fewer rules and let the harness pick one prioritised `HINT` line instead of several hint fields that can conflict.
