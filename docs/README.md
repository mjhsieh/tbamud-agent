# MUD — Docs Index

Long-lived documentation for the Dockerized tbaMUD + local-model agent project.
Operational facts live in [`handoff.md`](handoff.md) and [`../README.md`](../README.md);
reasoning and background live here.

| Doc | Description |
| --- | --- |
| [handoff.md](handoff.md) | Current state: server, Python agent, MCP server, character progress, next-session goals. |
| [decisions.md](decisions.md) | Decision log (ADR-001..003): tbaMUD in Docker, Python harness, retirement of the Swift agent. |
| [plan.md](plan.md) | Single active TODO / backlog (with completed items collapsed at the bottom). |
| [learnings.md](learnings.md) | Gotchas and measurements: tbaMUD build, FoundationModels limits, apfel behaviour, memory design, MCP schemas. |
| [reviews/agy-opus-2026-12-17.md](reviews/agy-opus-2026-12-17.md) | Review of the MCP harness (2026-12-17, Claude Opus): bugs, design concerns, where `apfel` fell short. |
| [reviews/claude-deepseek-2026-12-17.md](reviews/claude-deepseek-2026-12-17.md) | Full-project review (2026-12-17, Claude Code / deepseek-v4.1-flash-cc): divergent engines, dead code, blind-eval proposal, sequencing. |
| [reviews/opencode-deepseek-2026-12-17.md](reviews/opencode-deepseek-2026-12-17.md) | Follow-up review (2026-12-17, OpenCode / DeepSeek V4.1 Flash): edge-case bugs, OpenAI helper dedup, doc drift. |
| [reviews/agy-opus-2026-12-19.md](reviews/agy-opus-2026-12-19.md) | Review (2026-12-19, Antigravity / Claude Opus): container persistence, room-TTL map loss, `recover` arrival checks, live HINT adherence, socket EOF. |

## Layout note

The repo currently uses flat files (`decisions.md`, `plan.md`, …). The
`claude_personal` convention is `docs/decisions/NNNN-kebab-title.md` with an
append-only log, plus `docs/designs/` and a findings folder (`docs/learning/` or
`docs/notes/`). Migrate before the decision log grows further; every new doc must
be added to this index.
