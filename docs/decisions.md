# Decision Log

## ADR-001: Classic Pre-Built MUD (tbaMUD) in Docker + Native Swift Agent
- **Date**: 2026-12-16
- **Status**: Accepted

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

