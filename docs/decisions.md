# Decision Log

## ADR-001: Classic Pre-Built MUD (tbaMUD) in Docker + Native Swift Agent
- **Date**: 2026-12-16
- **Status**: Accepted (Decision 2 — Swift CLI runtime — superseded by ADR-003)

### Context
We want a minimal setup where Apple's on-device Foundation Model plays a MUD with a goal of exploring and increasing a score (XP, gold coins, level).

### Decisions
1. **MUD Server**: Use a classic pre-built MUD (**tbaMUD**) running inside **Docker** (exposing Telnet on `localhost:4000`).
   - *Why*: Provides rooms, mobs, XP, gold, levels, and `score` out of the box without building a world from scratch, while keeping C build dependencies isolated in a container.
2. **AI Agent Runtime**: Run a **native Swift CLI** on macOS using `FoundationModels` and `Network` (`NWConnection`).
   - *Why*: `FoundationModels` is only available natively on Apple Silicon macOS (cannot run inside a Linux Docker container).
3. **Login / Character Creation**: Handle deterministically in Swift (state machine matching login/creation prompts) rather than spending LLM tokens on signup prompts.
4. **Prompting Strategy**: Use **pinned state** (goal + latest `score` snapshot) + a **sliding window** of recent turns, with `@Generable` structured output to emit a single clean MUD command per turn.

## ADR-002: Lightweight Python Harness via `apfel --serve`
- **Date**: 2026-12-16
- **Status**: Accepted (alternative to Swift CLI in `agent/`)

### Context
Iterating on prompting, room memory, and score heuristics in Swift requires a compile step. `~/local/bin/apfel` (`v1.16.0`) provides an OpenAI-compatible HTTP server (`apfel --serve`) backed by Apple's `FoundationModels` framework.

### Decision
Add a zero-dependency Python stdlib harness (`agent-py/mud_agent.py`) that talks to `apfel --serve --permissive` (`http://127.0.0.1:11434/v1/chat/completions`, model `apple-foundationmodel`) and connects to `tbamud` on `localhost:4000`.

## ADR-003: Retire the Swift `agent/` Harness
- **Date**: 2026-12-17
- **Status**: Accepted

### Context
ADR-001 Decision 2 chose a native Swift CLI (`agent/`, `FoundationModels` + `NWConnection`) as the agent runtime. ADR-002 added the Python harness as an alternative. Every subsequent feature — hybrid navigation, room memory, combat handling, MCP server, autopilot — landed in `agent-py/`; `agent/` received no changes after the initial commit and nothing referenced it.

### Decision
Delete `agent/` entirely. The Python harness plus `apfel` (HTTP `--serve` or CLI `--schema`/`--mcp`) is the only agent runtime. The MUD server (ADR-001 Decision 1) and the deterministic-login and pinned-state/structured-output strategies (Decisions 3–4) still apply and are implemented in `agent-py/`.

### Alternatives considered
- **Keep `agent/` as a reference implementation**: rejected — git history retains it (`5e137ea`) if ever needed.
- **Port it to Xcode/SwiftPM as a maintained build target**: rejected — no user of it, and it duplicates the Python harness.

### Consequences
- No Swift toolchain or `.build/` artifacts are required to work in this repo; the Swift entries in `.gitignore` were removed with the directory.
- `FoundationModels` behaviour notes from that harness remain in `docs/learnings.md` §2, since the same model runs behind `apfel`.

