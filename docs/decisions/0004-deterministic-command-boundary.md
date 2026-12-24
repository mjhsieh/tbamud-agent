# ADR-004: Deterministic Command Boundary & Room Context

- **Date**: 2026-12-24
- **Status**: Accepted

## Context
Live 60-turn runs with the small local model (`apfel`) exposed three failure modes that prompt rules alone did not fix:

1. The model sometimes ignored `EXITS: w->...` and repeatedly issued non-existent moves (`e`, `s`) in a one-exit room.
2. After a failed move, `session.last_output` contained only `Alas, you cannot go that way...`; because the prompt fed `last_output` as `SERVER:`, the model lost the current room description even though memory still knew the exits.
3. The model occasionally emitted natural-language-ish verbs from its thought (e.g. `talk head postmaster`) rather than real tbaMUD commands.

tbaMUD also has room-specific verbs (`list`, `buy`, `sell`, `practice`, `pull`, etc.) that may fail outside their room, so globally blocking unknown verbs would discard valid actions.

## Decision
Treat the LLM as an **untrusted intent proposer** and keep a deterministic command boundary in the Python harness:

1. **Translate natural-language verbs to canonical commands** instead of blocking them. Currently `talk <npc>` (and `talk to/with/at <npc>`) rewrites to `look <npc>`, matching the existing `look <npc>` vendor/NPC-role workflow.
2. **Validate bare movement commands against the current room's known exits** (`guard_invalid_move`). Invalid moves are replaced by the HINT command when it is a valid exit, otherwise by a known valid exit (preferring non-`failed` exits and avoiding immediate reverse movement).
3. **Provide a deterministic fallback HINT** when there are no unexplored exits and no mapped path target: use the current room's known neighbor exits (`Leave room -> use '<dir>'`).
4. **Preserve the last real room description** in `MudSession.last_room_output`. When the current `last_output` contains no `[Exits: ...]` block (e.g. a move error), the prompt includes `ROOM_CONTEXT (unchanged):` alongside `SERVER:` and `LAST_ERROR:`.
5. Apply the same command pipeline in both the MCP `MudSession.autopilot()` path and the CLI `mud_agent.py` path.

The guard ordering is: natural-language translation -> teleporter gate -> invalid-command guard -> invalid-move guard -> unneeded-consumption guard.

## Alternatives considered
- **Rely on stronger prompt wording / examples**: rejected — the model still ignored `EXITS` and emitted `talk`; prompt rules are advisory for a ~3B model.
- **Block `talk` and all unknown verbs globally**: rejected — tbaMUD has room/shop-specific verbs, and `talk` is a natural-language alias rather than a malformed action. Translate known aliases; let the room/server answer for other verbs.
- **Re-issue `look` automatically after every failed move**: rejected — costs turns and hides the error; storing the last room description keeps both error and room context in the prompt without extra server calls.

## Consequences
- The model can no longer execute a movement direction absent from the current room's mapped exits, and non-room outputs no longer drop room context.
- `talk <npc>` now performs a `look <npc>` (useful for NPC role/vendor classification) rather than returning `Huh!?!`.
- The fallback HINT is intentionally local (valid exit only). It prevents invalid-command loops but is not yet goal-directed; with no reachable unexplored/path target it can oscillate between adjacent rooms. A follow-up should route toward a town exit / hunting target and reconcile stale `failed` edges with `edge_meta` lock TTLs.
- Both autopilot paths must call `translate_llm_command` / `guard_invalid_move`; tests in `agent-py/test_mud_harness.py` cover translation, movement rewriting, fallback hints, and `ROOM_CONTEXT`.
