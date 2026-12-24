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

from mud_lib import MudSession, parse_score_stats, truncate  # noqa: E402
from mud_lib import advisor as advisor_mod  # noqa: E402
from mud_lib.llm import ask_apfel_cli, ask_openai  # noqa: E402
from mud_lib.policy import guard_invalid_command, guard_invalid_move, guard_teleporter_command, guard_unneeded_consumption, translate_llm_command  # noqa: E402
from mud_lib.session import DEFAULT_JSONL_BACKUPS, DEFAULT_MAX_JSONL_BYTES, rotate_file_if_needed  # noqa: E402

DEFAULT_GOAL = "explore and battle safe monsters for XP, collect gold coins"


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
    parser.add_argument("--timeout", type=int, default=120, help="HTTP timeout in seconds for --api-url")
    parser.add_argument("--apfel-cli", action="store_true", help="Use local apfel CLI (--schema) instead of --api-url")
    parser.add_argument("--hint-only", action="store_true", help="Execute deterministic HINT directly when present, calling LLM only when HINT is None")
    parser.add_argument("--goal", default=DEFAULT_GOAL, help="High-level goal passed to the model")
    parser.add_argument("--personality", default="", help="Optional player personality/priorities")
    parser.add_argument("--advisor", action="store_true", help="Enable stall-triggered strategic advisor (apfel CLI)")
    parser.add_argument("--memory", default="", help="Path to JSON memory file")
    parser.add_argument("--memory-ttl", type=float, default=0.0, help="Expire rooms/notes older than N hours (0 to disable)")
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
    trace: list[str] = []
    goal = args.goal
    advisor_cmd: str | None = None
    steps_since_progress = 0
    hint_total = 0
    hint_followed = 0
    visited_rooms: set[str] = set()
    revisit_steps = 0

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
        if args.personality.strip():
            session.personality = args.personality.strip()
        print(f"[OPENING]\n{session.last_output}\n", flush=True)

        session.act("score")
        start_stats = parse_score_stats(session.last_output)
        final_stats = dict(start_stats)
        if session.current_room:
            start_stats["room"] = session.current_room
            final_stats["room"] = session.current_room
            visited_rooms.add(session.current_room)

        turn = 1
        while args.turns == 0 or turn <= args.turns:
            if "Make your choice:" in session.last_output:
                print("[RESPAWN ->] 1", flush=True)
                session.act("1")
                print(f"[SERVER]\n{session.last_output}\n", flush=True)
                continue

            assert session.memory is not None
            rooms_before = len(session.memory.data["rooms"])
            xp_before = final_stats.get("xp", 0)
            gold_before = final_stats.get("gold", 0)
            note = ""
            hint_line: str | None = None
            hint_cmd: str | None = None
            override_cmd = advisor_cmd or session._pop_override_command()
            advisor_cmd = None
            if override_cmd is not None:
                command, thought = override_cmd, "dashboard manual override"
            elif args.policy == "script":
                if not script_queue:
                    break
                command, thought = script_queue.popleft(), "(script policy)"
            elif args.policy == "random":
                exits = session.memory.data["rooms"].get(session.current_room or "", {}).get("exits", [])
                command = rng.choice(exits or ["n", "s", "e", "w", "look", "score"])
                thought = "(random policy)"
            else:
                hint_line = session._current_hint()
                hint_cmd = session._extract_hint_command(hint_line)
                if (
                    hint_cmd in ("flee", "wake", "stand", "recall", "recover")
                    or (hint_cmd or "").lower().startswith(("consider ", "open ", "goto "))
                    or (hint_line or "").startswith("Follow path ->")
                    or (session.position == "sleeping" and hint_cmd in ("wait", "score"))
                ):
                    command, thought = hint_cmd, f"(guardrail: {hint_line})"
                elif args.hint_only and hint_cmd is not None:
                    command, thought = hint_cmd, f"(hint-only: {hint_line})"
                else:
                    prompt = session._build_apfel_prompt(
                        goal,
                        recent,
                        personality=session.personality,
                        sanitize=args.apfel_cli,
                    )
                    llm_calls += 1
                    try:
                        if args.apfel_cli:
                            thought, command, note = ask_apfel_cli(prompt)
                        else:
                            thought, command, note = ask_openai(
                                args.api_url,
                                args.model,
                                prompt,
                                args.api_key,
                                timeout=args.timeout,
                            )
                    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, json.JSONDecodeError, KeyError, RuntimeError) as exc:
                        print(f"[AI ERROR turn {turn}] {exc}. Falling back to 'look'.", flush=True)
                        thought, command, note = "API fallback", "look", ""
                    translated_cmd = translate_llm_command(command)
                    if translated_cmd is not None:
                        thought = f"(translated natural cmd: {command}; {thought})"
                        command, note = translated_cmd, ""
                    elif (blocked_cmd := guard_teleporter_command(session, command, hint_cmd)) is not None:
                        thought = f"(blocked teleporter cmd: {command}; {thought})"
                        command, note = blocked_cmd, ""
                    elif (blocked_cmd := guard_invalid_command(session, command, hint_cmd)) is not None:
                        thought = f"(blocked invalid cmd: {command}; {thought})"
                        command, note = blocked_cmd, ""
                    elif (blocked_cmd := guard_invalid_move(session, command, hint_cmd)) is not None:
                        thought = f"(blocked invalid move: {command}; {thought})"
                        command, note = blocked_cmd, ""
                    elif (blocked_cmd := guard_unneeded_consumption(session, command, hint_cmd)) is not None:
                        thought = f"(blocked unneeded consumption: {command}; {thought})"
                        command, note = blocked_cmd, ""

            if hint_cmd is not None:
                hint_total += 1
                cmd_norm = command.strip().lower()
                if cmd_norm == hint_cmd.lower() or ("'kick' or 'wait'" in (hint_line or "") and cmd_norm in ("kick", "wait")):
                    hint_followed += 1

            room_before = session.current_room
            tag = "[OVERRIDE" if override_cmd is not None else f"[{args.policy.upper()}"
            session.log_live(f"{tag} #{turn}] hint={hint_line!r} | cmd={command!r} | thought={thought}")
            print(f"[TURN {turn}] thought: {thought}", flush=True)
            print(f"[TURN {turn} ->] {command}", flush=True)
            session.act(command, note=note)
            session.auto_open_door_if_closed(command)
            commands_sent += 1
            steps_run += 1

            out = session.last_output
            print(f"[SERVER]\n{out}\n", flush=True)
            trace.append(f"{turn}. {command} -> {session.current_room or '?'} ({thought})")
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
                if session.current_room in visited_rooms:
                    revisit_steps += 1
                else:
                    visited_rooms.add(session.current_room)

            session.log_gameplay_step({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "version": session.code_version,
                "step": turn,
                "goal": goal,
                "room": room_before,
                "room_after": session.current_room,
                "hint": hint_line,
                "cmd": command,
                "thought": thought,
                "hp": parsed.get("hp"),
                "mv": parsed.get("mv"),
                "output": truncate(out, 800),
                **({"death": session.last_death} if session._death_this_act and session.last_death is not None else {}),
            })

            made_progress = (
                len(session.memory.data["rooms"]) > rooms_before
                or final_stats.get("xp", 0) > xp_before
                or final_stats.get("gold", 0) > gold_before
            )
            steps_since_progress = 0 if made_progress else steps_since_progress + 1
            if args.advisor and args.policy == "llm" and not args.hint_only and advisor_mod.should_advise(steps_since_progress):
                new_goal, next_cmd, adv_reason = advisor_mod.advise_goal_apfel(session, goal, trace[-6:])
                if new_goal != goal or next_cmd:
                    session.log_live(f"[ADVISOR #{turn}] reason={adv_reason!r} | goal={new_goal!r} | cmd={next_cmd!r}")
                    print(f"[ADVISOR #{turn}] reason={adv_reason} | goal={new_goal} | cmd={next_cmd}", flush=True)
                goal = new_goal
                advisor_cmd = next_cmd
                steps_since_progress = 0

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
            "unique_rooms": len(visited_rooms),
            "revisit_steps": revisit_steps,
            "revisit_ratio": round(revisit_steps / max(1, steps_run), 3),
            "ghost_exits": session.ghost_exits,
            "wall_seconds": wall_seconds,
            "xp_per_min": round((xp_gain / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0,
        }
        if session.last_death is not None:
            summary["death"] = session.last_death
        runs_dir.mkdir(parents=True, exist_ok=True)
        summaries_path = runs_dir / "summaries.jsonl"
        rotate_file_if_needed(summaries_path, DEFAULT_MAX_JSONL_BYTES, DEFAULT_JSONL_BACKUPS)
        with summaries_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary) + "\n")
        print(f"[TELEMETRY] login_ok={login_ok} xp_gain={xp_gain} gold_gain={gold_gain} kills={kills} deaths={deaths} wall={wall_seconds}s", flush=True)
        session.close_quietly()


if __name__ == "__main__":
    main()
