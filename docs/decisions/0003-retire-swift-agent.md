# ADR-003: Retire the Swift `agent/` Harness

- **Date**: 2026-12-17
- **Status**: Accepted

## Context
[ADR-001](0001-tbamud-docker-and-swift-agent.md) Decision 2 chose a native Swift CLI (`agent/`, `FoundationModels` + `NWConnection`) as the agent runtime. [ADR-002](0002-python-harness-apfel-serve.md) added the Python harness as an alternative. Every subsequent feature — hybrid navigation, room memory, combat handling, MCP server, autopilot — landed in `agent-py/`; `agent/` received no changes after the initial commit and nothing referenced it.

## Decision
Delete `agent/` entirely. The Python harness plus `apfel` (HTTP `--serve` or CLI `--schema`/`--mcp`) is the only agent runtime. The MUD server (ADR-001 Decision 1) and the deterministic-login and pinned-state/structured-output strategies (Decisions 3–4) still apply and are implemented in `agent-py/`.

## Alternatives considered
- **Keep `agent/` as a reference implementation**: rejected — git history retains it (`5e137ea`) if ever needed.
- **Port it to Xcode/SwiftPM as a maintained build target**: rejected — no user of it, and it duplicates the Python harness.

## Consequences
- No Swift toolchain or `.build/` artifacts are required to work in this repo; the Swift entries in `.gitignore` were removed with the directory.
- `FoundationModels` behaviour notes from that harness remain in [`../learnings.md`](../learnings.md) §2, since the same model runs behind `apfel`.
