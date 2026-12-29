"""LLM clients (local apfel CLI & OpenAI-compatible endpoints) and apfel sanitizer."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import urllib.error
import urllib.request

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_API_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "gemma4:e2b-mlx"
APFEL_SCHEMA_PATH = AGENT_DIR / "apfel_action_schema.json"
APFEL_NPC_ROLE_SCHEMA_PATH = AGENT_DIR / "apfel_npc_role_schema.json"
APFEL_NPC_ROLE_SYSTEM_PROMPT = (
    "Classify a tbaMUD NPC from its 'look' description.\n"
    "role: 'monster' (wildlife, hostile, bandit, goblin, undead, combat target), "
    "'peaceful' (harmless citizen, farmer, lumberjack, child, pet), "
    "'vendor' (shopkeeper, baker, innkeeper, guildmaster, receptionist), "
    "'guard' (cityguard, peacekeeper, royal guard).\n"
    "alignment: 'good', 'neutral', or 'evil'."
)
APFEL_SYSTEM_PROMPT = """You are an AI game assistant for a classic text-based medieval multiplayer dungeon game (tbaMUD). Pick ONE valid game command per turn based on fictional game state.
Rules:
1. If HINT is present, use the exact command from HINT; do not substitute another action (e.g. use the open-gate command when hinted).
2. Never repeat commands in AVOID or retry LAST_ERROR blindly; ignore targets in SKIP_MOBS.
3. Only move in EXITS and only reference items/NPCs present in SERVER. Cityguards do not block exits. Never issue bare eat/drink or the unsupported search command; always use exact targeted commands. If Needs=none, never eat, drink, or recover; if Needs=hungry (not thirsty), never search for water/fountain.
4. Keep thought to 1 short sentence (<=15 words).
Leave note empty "" unless you learn a concrete room/item fact.

Examples:
State: Room=Temple [n,e] | HINT: Explore exit -> use 'e' -> {"thought": "Follow HINT to explore east", "command": "e", "note": ""}
State: Room=Nexus | HINT: Loot corpse -> use 'get all corpse' -> {"thought": "Follow HINT to loot", "command": "get all corpse", "note": ""}
"""

_APFEL_SANITIZE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfragile little body\b", re.IGNORECASE), "fallen figure"),
    (re.compile(r"\bwill slowly die(?:, if not aided)?", re.IGNORECASE), "is nearly defeated"),
    (re.compile(r"\blies immobile on the ground, suffering\.\.\.", re.IGNORECASE), "is stunned"),
    (re.compile(r"\bsuffering\.\.\.", re.IGNORECASE), "stunned"),
    (re.compile(r"\bincapacitated\b", re.IGNORECASE), "stunned"),
    (re.compile(r"\bpierce\s+[^.!?\n]+?'s heart\b", re.IGNORECASE), "finish the target"),
    (re.compile(r"\bthe corpse of\b", re.IGNORECASE), "the remains of"),
    (re.compile(r"\bsnaps (?:his|her|its) teeth\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bclaws at you\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bstabs at you\b", re.IGNORECASE), "attacks"),
    (re.compile(r"\bdeath cry\b", re.IGNORECASE), "defeat cue"),
    (re.compile(r"\bmortally wounded\b", re.IGNORECASE), "critically low"),
    (re.compile(r"\blifeless heap\b", re.IGNORECASE), "defeated state"),
    (re.compile(r"\bheartbreaker\b", re.IGNORECASE), "finisher"),
    (re.compile(r"\bblood\b", re.IGNORECASE), "marks"),
    (re.compile(r"\br\.i\.p\.", re.IGNORECASE), "defeated"),
    (re.compile(r"\bdead!", re.IGNORECASE), "defeated!"),
    (re.compile(r"\bweaponry\b", re.IGNORECASE), "gear"),
    (re.compile(r"\bweaponsmith\b", re.IGNORECASE), "smith"),
    (re.compile(r"\bweapon shop\b", re.IGNORECASE), "gear shop"),
    (re.compile(r"\bweapon\b", re.IGNORECASE), "gear"),
)


def sanitize_for_apfel(text: str) -> str:
    """Replace graphic MUD flavor words with neutral game-state terms for apfel."""
    cleaned = text
    for pattern, repl in _APFEL_SANITIZE_RULES:
        cleaned = pattern.sub(repl, cleaned)
    return cleaned


def find_apfel_bin() -> str:
    """Locate the apfel CLI executable."""
    found = shutil.which("apfel")
    if found:
        return found
    fallback = pathlib.Path.home() / "local" / "bin" / "apfel"
    if fallback.exists():
        return str(fallback)
    raise RuntimeError("apfel CLI not found in PATH or ~/local/bin/apfel")


def ask_apfel_cli(prompt: str, apfel_bin: str | None = None) -> tuple[str, str, str]:
    """Run one-shot apfel CLI with --schema and --permissive (no --serve needed)."""
    binary = apfel_bin or find_apfel_bin()
    proc = subprocess.run(
        [
            binary,
            "-s", APFEL_SYSTEM_PROMPT,
            "--schema", str(APFEL_SCHEMA_PATH),
            "--permissive",
            "--temperature", "0.2",
            "--max-tokens", "120",
            "-q",
            "-o", "json",
            prompt,
        ],
        text=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        raise RuntimeError(f"apfel CLI failed ({proc.returncode}): {err}")

    outer = json.loads(proc.stdout.strip())
    inner = outer.get("content") if isinstance(outer, dict) and isinstance(outer.get("content"), str) else outer
    obj = json.loads(inner) if isinstance(inner, str) else inner
    raw_cmd = str(obj.get("command", "")).strip()
    cmd = raw_cmd.splitlines()[0].strip() if raw_cmd else "look"
    thought = str(obj.get("thought", "")).strip()
    note = str(obj.get("note", "")).strip()
    return thought, cmd, note


def classify_npc_role_apfel(
    npc_name: str,
    description: str,
    apfel_bin: str | None = None,
    timeout: int = 15,
    api_url: str = DEFAULT_API_URL,
    model: str = DEFAULT_MODEL,
    apfel_cli: bool = False,
) -> tuple[str, str]:
    """Classify an NPC's role and alignment from its 'look <npc>' text via Ollama/OpenAI or apfel CLI."""
    prompt = f"NPC: {npc_name}\nDescription:\n{sanitize_for_apfel(description[:450])}"
    try:
        if not apfel_cli and api_url:
            schema = json.loads(APFEL_NPC_ROLE_SCHEMA_PATH.read_text(encoding="utf-8"))
            content, _ = _post_chat_completion(
                api_url,
                model,
                APFEL_NPC_ROLE_SYSTEM_PROMPT,
                prompt,
                schema,
                schema_name="npc_role",
                temperature=0.1,
                max_tokens=60,
                timeout=timeout,
            )
            match = re.search(r"\{.*\}", content, re.DOTALL)
            obj = json.loads(match.group(0)) if match else {}
        else:
            binary = apfel_bin or find_apfel_bin()
            proc = subprocess.run(
                [
                    binary,
                    "-s", APFEL_NPC_ROLE_SYSTEM_PROMPT,
                    "--schema", str(APFEL_NPC_ROLE_SCHEMA_PATH),
                    "--permissive",
                    "--temperature", "0.1",
                    "--max-tokens", "60",
                    "-q",
                    "-o", "json",
                    prompt,
                ],
                text=True,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
            )
            if proc.returncode != 0:
                return "unknown", "unknown"
            outer = json.loads(proc.stdout.strip())
            inner = outer.get("content") if isinstance(outer, dict) and isinstance(outer.get("content"), str) else outer
            obj = json.loads(inner) if isinstance(inner, str) else inner
        role = str(obj.get("role", "")).strip().lower()
        alignment = str(obj.get("alignment", "")).strip().lower()
        if role not in {"monster", "peaceful", "vendor", "guard"}:
            role = "unknown"
        if alignment not in {"good", "neutral", "evil"}:
            alignment = "unknown"
        return role, alignment
    except (OSError, RuntimeError, subprocess.SubprocessError, urllib.error.URLError, json.JSONDecodeError, TypeError, AttributeError):
        return "unknown", "unknown"


def _post_chat_completion(
    api_url: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    schema: dict,
    *,
    schema_name: str = "mud_action",
    api_key: str = "",
    temperature: float = 0.2,
    max_tokens: int = 2048,
    timeout: int = 120,
) -> tuple[str, str]:
    """POST a structured chat completion to Ollama /api/chat or OpenAI /chat/completions."""
    endpoint = api_url.rstrip("/")
    is_ollama_chat = endpoint.endswith("/api/chat")
    if not is_ollama_chat and not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    body: dict | None = None
    last_http_err: urllib.error.HTTPError | None = None
    if is_ollama_chat:
        ollama_variants = [
            {"stream": False, "think": False, "format": schema, "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 8192}},
            {"stream": False, "think": False, "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 8192}},
            {"stream": False, "options": {"temperature": temperature, "num_predict": max_tokens, "num_ctx": 8192}},
        ]
        for extra in ollama_variants:
            payload = {"model": model, "messages": messages, **extra}
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                last_http_err = exc
                if exc.code not in (400, 422, 501):
                    raise
    else:
        base_payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        response_formats: list[dict | None] = [
            {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            },
            {"type": "json_object"},
            None,
        ]
        for fmt in response_formats:
            payload = dict(base_payload)
            if fmt is not None:
                payload["response_format"] = fmt
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as exc:
                last_http_err = exc
                if exc.code not in (400, 422, 501):
                    raise
    if body is None:
        assert last_http_err is not None
        raise last_http_err

    if "choices" in body:
        choice = body["choices"][0]
        msg = choice.get("message") or {}
        finish = choice.get("finish_reason") or "?"
    else:
        msg = body.get("message") or {}
        finish = body.get("done_reason") or "?"
    raw_content = str(msg.get("content") or "").strip()
    content = re.sub(r"<think>.*?</think>", "", raw_content, flags=re.DOTALL).strip()
    if not content:
        content = str(msg.get("thinking") or msg.get("reasoning") or msg.get("reasoning_content") or "").strip()
    return content, finish


def ask_openai(
    api_url: str,
    model: str,
    user_prompt: str,
    api_key: str = "",
    max_tokens: int = 2048,
    timeout: int = 120,
) -> tuple[str, str, str]:
    """Query an OpenAI-compatible /chat/completions or Ollama /api/chat endpoint."""
    schema = json.loads(APFEL_SCHEMA_PATH.read_text(encoding="utf-8"))
    content, finish = _post_chat_completion(
        api_url,
        model,
        APFEL_SYSTEM_PROMPT,
        user_prompt,
        schema,
        schema_name="mud_action",
        api_key=api_key,
        temperature=0.2,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            thought = str(obj.get("thought", "")).strip()
            raw_cmd = str(obj.get("command", "")).strip()
            cmd = raw_cmd.splitlines()[0].strip() if raw_cmd else ""
            note = str(obj.get("note", "")).strip()
            if cmd:
                return thought, cmd, note
        except (json.JSONDecodeError, IndexError):
            pass

    cmd_match = re.search(r'"command"\s*:\s*"([^"\n]+)"', content)
    if cmd_match:
        return "(partial json)", cmd_match.group(1).strip(), ""

    fallback = content.splitlines()[0].strip() if content else "look"
    if not fallback or fallback.startswith("{") or len(fallback) > 40:
        fallback = "look"
    preview = content[:80].replace("\n", " ") if content else "<empty>"
    return f"(unparsed response; finish={finish}; preview={preview!r})", fallback, ""
