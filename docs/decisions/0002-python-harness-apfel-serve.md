# ADR-002: Lightweight Python Harness via `apfel --serve`

- **Date**: 2026-12-16
- **Status**: Accepted (alternative to Swift CLI in `agent/`)

## Context
Iterating on prompting, room memory, and score heuristics in Swift requires a compile step. `~/local/bin/apfel` (`v1.16.0`) provides an OpenAI-compatible HTTP server (`apfel --serve`) backed by Apple's `FoundationModels` framework.

## Decision
Add a zero-dependency Python stdlib harness (`agent-py/mud_agent.py`) that talks to `apfel --serve --permissive` (`http://127.0.0.1:11434/v1/chat/completions`, model `apple-foundationmodel`) and connects to `tbamud` on `localhost:4000`.
