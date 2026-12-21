# Reviews — Status Tracker

Quick index so readers don't re-triage findings that have already been fixed.
Individual reviews are preserved verbatim as historical snapshots.

| Review | Scope | Key Open Items |
| --- | --- | --- |
| [agy-opus-2026-12-17.md](agy-opus-2026-12-17.md) | Initial MCP harness & `apfel` eval | **All fixed** (schema order, 5 harness bugs, `unittest` suite, `live.log` rotation). |
| [claude-deepseek-2026-12-17.md](claude-deepseek-2026-12-17.md) | Full-project architecture review | **All key items fixed** (single `MudSession` engine, `unexplored` vs `failed`, split-`IAC`, `--blind` eval). |
| [opencode-deepseek-2026-12-17.md](opencode-deepseek-2026-12-17.md) | Follow-up edge-case review | **Open:** replay tests for `login_tbamud`, `read_turn` debounce loop, and multi-step `goto`/door failure (#10). |
| [agy-opus-2026-12-19.md](agy-opus-2026-12-19.md) | Durability, live adherence & hygiene | **Open:** pin tbaMUD commit in `server/Dockerfile` (#1), tighten `MemoryStore` migration rule (#2), ANSI mob/object classification (#5). |

## Finding Status (`agy-opus-2026-12-19.md`)

| # | Finding | Status |
| --- | --- | --- |
| 1 | Compose volume for `/opt/tbamud/lib`, `127.0.0.1` bind | **Fixed** (pin tbaMUD commit in `Dockerfile` still **open**) |
| 2 | Room `ttl_hours=0.0` + atomic `save()` + `.bak` fallback | **Fixed** (tighten migration rule still **open**) |
| 3 | `_goto_target()` arrival gating in `recover()` | **Fixed** |
| 4 | Log `HINT:` adherence + `hint_only: true` mode | **Fixed** |
| 5 | ANSI color mob/object classification | **Open** (interim `skip_words` tightened) |
| 6 | Raise `ConnectionError` on socket EOF | **Fixed** |
| 7 | `sanitize_for_apfel` docs & `sanitize=False` option | **Fixed** |
| 8 | Split `mud_mcp.py` (`llm.py`, `policy.py`, hot reload) | **Fixed** (`58683e7`) |
| 9 | `initialize` version negotiation, `TBAMUD_PASSWORD`, timeout note | **Fixed** (`58683e7`) |
| 10 | Root `README.md`, `handoff.md` refresh, `docs/reviews/` & `docs/decisions/` | **Fixed** |
