#!/usr/bin/env python3
"""Thin CLI runner over MudSession (mud_mcp.py) with LLM, random, and script policies."""

from __future__ import annotations

import argparse
import collections
import json
import pathlib
import random
import re
import socket
import sys
import time
import urllib.error
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib import parse_score_stats, truncate  # noqa: E402
from mud_mcp import (  # noqa: E402
    APFEL_SCHEMA_PATH,
    APFEL_SYSTEM_PROMPT,
    MudSession,
    ask_apfel_cli,
)

DEFAULT_GOAL = "hunt safe mobs for XP, collect gold coins, solve thirst > hunger"


def ask_openai(api_url: str, model: str, user_prompt: str, api_key: str = "") -> tuple[str, str, str]:
    """Query an OpenAI-compatible /chat/completions endpoint using the shared APFEL prompt/schema."""
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    schema = json.loads(APFEL_SCHEMA_PATH.read_text(encoding="utf-8"))
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": APFEL_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 150,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "mud_action", "schema": schema, "strict": True},
        },
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.loads(resp.read().decode("utf-8"))

    content = body["choices"][0]["message"]["content"].strip()
    match = re.search(r"\{.*\}", content, re.DOTALL)
    if match:
        try:
            obj = json.loads(match.group(0))
            thought = str(obj.get("thought", "")).strip()
            cmd = str(obj.get("command", "")).strip().splitlines()[0].strip()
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
    return "(unparsed response)", fallback, ""


def main() -> None:
    parser = argparse.ArgumentParser(description="CLI MUD runner backed by MudSession")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4000)
    parser.add_argument("--name", default="Mudge")
    parser.add_argument("--password", default="botpass1")
    parser.add_argument("--class", dest="char_class", default="w")
    parser.add_argument("--turns", type=int, default=15, help="0 for unlimited")
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--api-url", default="http://127.0.0.1:11434/v1/chat/completions")
    parser.add_argument("--model", default="apple-foundationmodel")
    parser.add_argument("--api-key", default="", help="Optional Bearer API key")
    parser.add_argument("--apfel-cli", action="store_true", help="Use local apfel CLI (--schema) instead of --api-url")
    parser.add_argument("--goal", default=DEFAULT_GOAL, help="High-level goal passed to the model")
    parser.add_argument("--memory", default="", help="Path to JSON memory file")
    parser.add_argument("--memory-ttl", type=float, default=24.0, help="Expire rooms/notes older than N hours (0 to disable)")
    parser.add_argument("--runs-dir", default="", help="Directory for episode summary JSONL logs")
    parser.add_argument("--policy", choices=["llm", "random", "script"], default="llm", help="Action policy: llm, random, or script")
    parser.add_argument("--actions", default="", help="Semicolon-separated commands for --policy script")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for --policy random")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    script_queue = collections.deque(a.strip() for a in args.actions.split(";") if a.strip())
    if args.policy == "script" and not script_queue:
        parser.error("--actions is required when --policy script is used.")

    mem_path = pathlib.Path(args.memory) if args.memory else (HERE / f"memory_{args.name.lower()}.json")
    runs_dir = pathlib.Path(args.runs_dir) if args.runs_dir else (HERE / "runs")
    session = MudSession(runs_dir=runs_dir)

    print(f"Connecting to {args.host}:{args.port} as {args.name} (memory={mem_path})...", flush=True)
    run_start_ts = time.monotonic()
    start_stats: dict = {}
    final_stats: dict = {}
    kills = 0
    deaths = 0
    llm_calls = 0
    commands_sent = 0
    steps_run = 0
    login_ok = False
    error_msg = ""
    recent: list[str] = []

    try:
        session.connect(
            name=args.name,
            password=args.password,
            char_class=args.char_class,
            host=args.host,
            port=args.port,
            memory_ttl=args.memory_ttl,
            memory_path=mem_path,
            enforce_repo_root=False,
        )
        login_ok = True
        print(f"[OPENING]\n{session.last_output}\n", flush=True)

        session.act("score")
        start_stats = parse_score_stats(session.last_output)
        final_stats = dict(start_stats)
        if session.current_room:
            start_stats["room"] = session.current_room
            final_stats["room"] = session.current_room

        turn = 1
        while args.turns == 0 or turn <= args.turns:
            if "Make your choice:" in session.last_output:
                print("[RESPAWN ->] 1", flush=True)
                session.act("1")
                print(f"[SERVER]\n{session.last_output}\n", flush=True)
                continue

            note = ""
            if args.policy == "script":
                if not script_queue:
                    break
                command, thought = script_queue.popleft(), "(script policy)"
            elif args.policy == "random":
                assert session.memory is not None
                exits = session.memory.data["rooms"].get(session.current_room or "", {}).get("exits", [])
                command = rng.choice(exits or ["n", "s", "e", "w", "look", "score"])
                thought = "(random policy)"
            else:
                prompt = session._build_apfel_prompt(args.goal, recent)
                llm_calls += 1
                try:
                    if args.apfel_cli:
                        thought, command, note = ask_apfel_cli(prompt)
                    else:
                        thought, command, note = ask_openai(args.api_url, args.model, prompt, args.api_key)
                except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, json.JSONDecodeError, KeyError, RuntimeError) as exc:
                    print(f"[AI ERROR turn {turn}] {exc}. Falling back to 'look'.", flush=True)
                    thought, command, note = "API fallback", "look", ""

            print(f"[TURN {turn}] thought: {thought}", flush=True)
            print(f"[TURN {turn} ->] {command}", flush=True)
            session.act(command, note=note)
            session.auto_open_door_if_closed(command)
            commands_sent += 1
            steps_run += 1

            out = session.last_output
            print(f"[SERVER]\n{out}\n", flush=True)
            recent.append(f"{command} -> {truncate(out, 100)}")
            recent = recent[-4:]

            if "R.I.P." in out and "You receive" in out:
                kills += 1
            if "You are dead!" in out:
                deaths += 1

            parsed = parse_score_stats(out)
            if parsed:
                final_stats.update(parsed)
            if session.current_room:
                final_stats["room"] = session.current_room

            time.sleep(max(0.0, args.delay))
            turn += 1

        print(f"[AGENT] Finished ({steps_run} turns). Saving and quitting...", flush=True)
        session.act("score")
        final_stats.update(parse_score_stats(session.last_output))
        session.disconnect()
    except Exception as exc:
        error_msg = str(exc)
        raise
    finally:
        wall_seconds = round(time.monotonic() - run_start_ts, 2)
        xp_gain = final_stats.get("xp", 0) - start_stats.get("xp", 0)
        gold_gain = final_stats.get("gold", 0) - start_stats.get("gold", 0)
        level_gain = final_stats.get("level", 1) - start_stats.get("level", 1)
        summary = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "name": args.name,
            "model": "apfel-cli" if args.apfel_cli else args.model,
            "policy": args.policy,
            "login_ok": login_ok,
            "error": error_msg,
            "steps_run": steps_run,
            "commands_sent": commands_sent,
            "llm_calls": llm_calls,
            "start": start_stats,
            "final": final_stats,
            "xp_gain": xp_gain,
            "gold_gain": gold_gain,
            "level_gain": level_gain,
            "kills": kills,
            "deaths": deaths,
            "rooms_known": len(session.memory.data["rooms"]) if session.memory else 0,
            "wall_seconds": wall_seconds,
            "xp_per_min": round((xp_gain / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0,
        }
        runs_dir.mkdir(parents=True, exist_ok=True)
        with (runs_dir / "summaries.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary) + "\n")
        print(f"[TELEMETRY] login_ok={login_ok} xp_gain={xp_gain} gold_gain={gold_gain} kills={kills} deaths={deaths} wall={wall_seconds}s", flush=True)
        session.close_quietly()


if __name__ == "__main__":
    main()
