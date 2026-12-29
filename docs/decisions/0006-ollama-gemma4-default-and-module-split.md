# ADR-006: Ollama `gemma4:e2b-mlx` Default and Policy/Dashboard Module Split

- **Date**: 2026-12-29
- **Status**: Accepted

## Context
1. Local `apfel` CLI (`FoundationModels`) frequently tripped content guardrails on normal tbaMUD combat/shop phrasing and required aggressive text sanitization (`sanitize_for_apfel()`), whereas Ollama `gemma4:e2b-mlx` over `/api/chat` (`think=false`, `format=schema`, `num_ctx=8192`) handles unsanitized `rich_context=True` prompts without guardrail rejections.
2. `agent-py/mud_agent.py` had switched its default to Ollama `gemma4:e2b-mlx`, while `MudSession.autopilot()`, `classify_npc_role_apfel()`, `mud_mcp.py`, and `eval_apfel.py` still defaulted to `apfel` CLI or `lfm2-8b-a1b`.
3. `agent-py/mud_lib/policy.py` (752 lines), `agent-py/dashboard.py` (789 lines), and `agent-py/test_skills_and_policy.py` (1,618 lines) had grown past the ~300–800 line range of neighboring modules.

## Decision
- **Shared Ollama default (`mud_lib/llm.py`)**: Define `DEFAULT_API_URL = "http://127.0.0.1:11434/api/chat"` and `DEFAULT_MODEL = "gemma4:e2b-mlx"`, share `_post_chat_completion()` between `ask_openai()` and `classify_npc_role_apfel()`, and default `MudSession`, `mud_autopilot`, `eval_apfel.py`, and `mud_agent.py` to Ollama `gemma4:e2b-mlx` (keeping `--apfel-cli` / `apfel_cli=True` as opt-in).
- **Module splits**:
  - Split `test_skills_and_policy.py` into `test_skills.py` and `test_policy.py` (sharing `test_support.py`).
  - Extract inline HTML/CSS/JS from `dashboard.py` (208 lines) into `agent-py/static/dashboard.html` (581 lines).
  - Split `mud_lib/policy.py` into `mud_lib/guards.py` (protection + guardrails), `mud_lib/prompt.py` (prompt assembly + `LESSONS:`/`EXAMPLES:`), and `mud_lib/policy.py` (tactical `prioritized_hint` engine + backward-compatible re-exports), adding `guards` and `prompt` to `_reload_if_changed()`.

## Consequences
- All entry points (`mud_agent.py`, `mud_mcp.py` `mud_autopilot`, `eval_apfel.py`, and `classify_npc_role_apfel()`) use the same default model and endpoint.
- Existing imports from `mud_lib.policy` continue to work via re-exports, while future edits to guardrails, prompt formatting, hints, or dashboard UI are isolated to smaller single-purpose files.
