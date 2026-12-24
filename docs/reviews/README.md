# Reviews — Status Tracker

Quick index so readers don't re-triage findings that have already been fixed.
Individual reviews are preserved verbatim as historical snapshots.

| Review | Scope | Key Open Items |
| --- | --- | --- |
| [agy-opus-2026-12-17.md](archive/agy-opus-2026-12-17.md) | Initial MCP harness & `apfel` eval (archived) | **All fixed** (schema order, 5 harness bugs, `unittest` suite, `live.log` rotation). |
| [claude-deepseek-2026-12-17.md](archive/claude-deepseek-2026-12-17.md) | Full-project architecture review (archived) | **All key items fixed** (single `MudSession` engine, `unexplored` vs `failed`, split-`IAC`, `--blind` eval). |
| [opencode-deepseek-2026-12-17.md](archive/opencode-deepseek-2026-12-17.md) | Follow-up edge-case review (archived) | **All key items fixed** (replay tests added for `login_tbamud`, `read_turn` debounce loop, and multi-step `goto`/door failure). |
| [agy-opus-2026-12-19.md](archive/agy-opus-2026-12-19.md) | Durability, live adherence & hygiene (archived) | **All fixed** (`server/Dockerfile` pinned to `ebb89782c772ea76e580524e13e1f71ba1dc5917`). |
| [opencode-deepseek-2026-12-23.md](opencode-deepseek-2026-12-23.md) | Post-Level-7 directional review: policy special-case creep, `mud_mcp.py` size, saturated eval, outcome metrics, doc drift | **All addressed** (`session.py`, `skills/*.json` + `propose_skills.py`, JSONL rotation + `dashboard.py` `Recent Runs`, `eval_apfel.py` `15/18`, `README.md`/`.gitignore`). |
| [opencode-deepseek-2026-12-24.md](opencode-deepseek-2026-12-24.md) | Follow-up after `62c0b1c`: recovery/oscillation fixes, ontology groundwork, plan/handoff refresh | **Most fixed** (`recover` guardrail, lock TTL vs `failed`, 60-turn live validation, doc drift); **Open**: advisor POC hardening. |
| [agy-sonnet-2026-12-24.md](agy-sonnet-2026-12-24.md) | Shallow first-pass review at `4be49ef`: hygiene, file size, loop duplication, world coupling | **False alarms**: `#4` (`memory.py` != runtime JSON, no `.swp`), `#5` (fixed in `e2ea50c`). **Open**: `#3` `mud_agent`/`autopilot` deduplication, `#1` split `session.py`/`test_mud_harness.py`, `#2`/`#6` externalize world constants & archive old reviews. |

## Finding Status (`agy-opus-2026-12-19.md`)

| # | Finding | Status |
| --- | --- | --- |
| 1 | Compose volume for `/opt/tbamud/lib`, `127.0.0.1` bind, pinned commit in `Dockerfile` | **Fixed** (`ebb89782c772`) |
| 2 | Room `ttl_hours=0.0` + atomic `save()` + `.bak` fallback + safe migration | **Fixed** |
| 3 | `_goto_target()` arrival gating in `recover()` | **Fixed** |
| 4 | Log `HINT:` adherence + `hint_only: true` mode | **Fixed** |
| 5 | ANSI color mob/object classification | **Fixed** (verified `CCGRN`/`CCYEL` in `act.informative.c`) |
| 6 | Raise `ConnectionError` on socket EOF | **Fixed** |
| 7 | `sanitize_for_apfel` docs & `sanitize=False` option | **Fixed** |
| 8 | Split `mud_mcp.py` (`llm.py`, `policy.py`, hot reload) | **Fixed** (`58683e7`) |
| 9 | `initialize` version negotiation, `TBAMUD_PASSWORD`, timeout note | **Fixed** (`58683e7`) |
| 10 | Root `README.md`, `handoff.md` refresh, `docs/reviews/` & `docs/decisions/` | **Fixed** |
