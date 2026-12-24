# MUD — Docs Index

Long-lived documentation for the Dockerized tbaMUD + local-model agent project.
Operational facts live in [`handoff.md`](handoff.md) and [`../README.md`](../README.md);
reasoning and background live here.

| Doc | Description |
| --- | --- |
| [handoff.md](handoff.md) | Current state: server, Python agent, MCP server, dashboard, character progress. |
| [plan.md](plan.md) | Single active TODO / backlog (with completed items collapsed at the bottom). |
| [design.md](design.md) | Harness design: turn loop, deterministic command boundary, world model, context preservation, reload boundaries. |
| [learnings.md](learnings.md) | Gotchas and measurements: tbaMUD build, FoundationModels limits, apfel behaviour, guardrails, ClawMud notes. |
| [decisions/](decisions/) | Architecture Decision Records (`0001`–`0005`): tbaMUD in Docker, Python harness, Swift retirement, command boundary, zone-scoped NPC protection. |
| [reviews/README.md](reviews/README.md) | Status tracker for all review docs (`open` / `fixed` findings). |
| [reviews/agy-opus-2026-12-17.md](reviews/agy-opus-2026-12-17.md) | Review of the MCP harness (2026-12-17, Claude Opus): bugs, design concerns, where `apfel` fell short. |
| [reviews/claude-deepseek-2026-12-17.md](reviews/claude-deepseek-2026-12-17.md) | Full-project review (2026-12-17, Claude Code / deepseek-v4.1-flash-cc): divergent engines, dead code, blind-eval proposal, sequencing. |
| [reviews/opencode-deepseek-2026-12-17.md](reviews/opencode-deepseek-2026-12-17.md) | Follow-up review (2026-12-17, OpenCode / DeepSeek V4.1 Flash): edge-case bugs, OpenAI helper dedup, doc drift. |
| [reviews/agy-opus-2026-12-19.md](reviews/agy-opus-2026-12-19.md) | Review (2026-12-19, Antigravity / Claude Opus): container persistence, room-TTL map loss, `recover` arrival checks, live HINT adherence, socket EOF. |
| [reviews/opencode-deepseek-2026-12-23.md](reviews/opencode-deepseek-2026-12-23.md) | Directional review (2026-12-23, OpenCode / DeepSeek V4.1 Flash): policy special-case creep, `mud_mcp.py` size, saturated eval, outcome metrics, doc drift. |
| [reviews/opencode-deepseek-2026-12-24.md](reviews/opencode-deepseek-2026-12-24.md) | Follow-up review (2026-12-24, OpenCode / DeepSeek V4.1 Flash): recovery/oscillation fixes, ontology groundwork, remaining `recover`/lock-TTL gaps. |

## Conventions

- New ADRs go in `docs/decisions/NNNN-kebab-title.md`.
- New reviews go in `docs/reviews/<client>-<model>-<YYYY-MM-DD>.md` and get a row in [`reviews/README.md`](reviews/README.md).
- Every new doc should be listed in this index.
