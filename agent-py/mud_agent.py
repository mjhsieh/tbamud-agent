#!/usr/bin/env python3
"""Minimal Python MUD agent using `apfel --serve` with persistent map & learning memory."""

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

from mud_lib import (  # noqa: E402
    DIR_ALIASES,
    EXITS_RE,
    REVERSE_DIR,
    MemoryStore,
    TelnetClient,
    is_in_combat,
    login_tbamud,
    parse_room,
    parse_score_stats,
    truncate,
)

PREFERRED_EXPLORE = {
    "The Temple Of Midgaard [d,e,n,s,w]": "n",
    "The Great Field Of Midgaard [e,n,s,w]": "e",
}

SYSTEM_PROMPT = """You are an autonomous player in a classic text MUD (tbaMUD).
Priority order: XP > HP > Equipment > Coin > Exploration.
Respond with a single JSON object and nothing else:
{"command": "<one valid MUD command>", "thought": "<short reasoning>", "note": "<optional short reusable fact to remember, or empty string>"}

Rules:
- Prefer unexplored exits listed in PINNED STATE instead of revisiting the same rooms.
- Only retreat if the server explicitly warns a zone is too high level, or use 'flee' if HP gets low / combat goes badly.
- Good starter commands: score, eq, i, look, read sign, consider <mob>, kill <mob>, get all corpse, wear all, open <dir>, flee, n, s, e, w, u, d.
- Be curious, not reckless: when you see an interesting object, sign, door, or NPC, inspect/interact with it ('examine <item>', 'read <sign>', 'open <dir>', 'look <target>', 'say hello', 'consider <mob>') rather than attacking unprovoked.
- Hostile mobs & combat: if a mob is hostile (attacks you or acts aggressively) or the room text explicitly tells you to kill it (e.g. "Kill him!"), engage aggressively with 'kill <target>' (use 'flee' only if HP gets critically low). Outside of those, only 'kill <target>' if 'consider <target>' says it is easy/safe.
- After defeating a monster, use 'get all corpse' to loot gold/items, and 'wear all' for gear.
- For "note", leave it "" (empty) on most turns. Only write a short concrete world fact (e.g. "The Reading Room has a teleporter and bulletin board"), never generic strategy advice.
- Never repeat a command listed under 'Avoid repeating here'.
"""


def ask_apfel(api_url: str, model: str, user_prompt: str, api_key: str = "") -> tuple[str, str, str]:
    endpoint = api_url.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint = f"{endpoint}/chat/completions"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.65,
        "max_tokens": 180,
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


def room_needs_llm(text: str, turn: int) -> bool:
    """Return True if the server output has combat, NPCs, items, or it's turn 1."""
    if turn == 1 or is_in_combat(text):
        return True
    match = EXITS_RE.search(text)
    if not match:
        return True
    after = text[match.end():].splitlines()
    for line in after:
        s = line.strip()
        if not s:
            continue
        if re.match(r"^\d+H\s+\d+M\s+\d+V\b", s):
            continue
        # Non-prompt line after [ Exits: ... ] means an NPC, item, or event is present.
        return True
    return False


def choose_navigation_step(memory: MemoryStore, current_room: str | None) -> str:
    """Pick the next exploration move deterministically using MemoryStore + BFS."""
    if not current_room or current_room not in memory.data["rooms"]:
        return "look"
    info = memory.data["rooms"][current_room]
    unexplored = [
        e for e in info["exits"]
        if e not in info["neighbors"] and e not in info["failed"]
    ]
    if unexplored:
        pref = PREFERRED_EXPLORE.get(current_room)
        return pref if pref in unexplored else unexplored[0]
    if (hint := memory.next_step_to_unexplored(current_room)) is not None:
        return hint[0]
    for e in info["exits"]:
        if e not in info["failed"]:
            return e
    return "look"


def main():
    parser = argparse.ArgumentParser(description="Python MUD agent with long-term map & learning memory")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4000)
    parser.add_argument("--name", default="Mudge")
    parser.add_argument("--password", default="botpass1")
    parser.add_argument("--class", dest="char_class", default="w")
    parser.add_argument("--turns", type=int, default=15, help="0 for unlimited")
    parser.add_argument("--window", type=int, default=8)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--api-url", default="http://127.0.0.1:11434/v1/chat/completions")
    parser.add_argument("--model", default="apple-foundationmodel")
    parser.add_argument("--api-key", default="", help="Optional Bearer API key")
    parser.add_argument("--memory", default="", help="Path to JSON memory file")
    parser.add_argument("--memory-ttl", type=float, default=24.0, help="Expire rooms/notes older than N hours (0 to disable)")
    parser.add_argument("--runs-dir", default="", help="Directory for episode summary JSONL logs")
    parser.add_argument("--no-hybrid", action="store_true", help="Let the LLM decide every turn instead of deterministic transit")
    parser.add_argument("--policy", choices=["llm", "random", "script"], default="llm", help="Action policy: llm, random, or script")
    parser.add_argument("--actions", default="", help="Semicolon-separated commands for --policy script")
    parser.add_argument("--seed", type=int, default=42, help="RNG seed for --policy random")
    args = parser.parse_args()

    rng = random.Random(args.seed)
    script_queue = collections.deque(a.strip() for a in args.actions.split(";") if a.strip())
    if args.policy == "script" and not script_queue:
        parser.error("--actions is required when --policy script is used.")

    mem_path = pathlib.Path(args.memory) if args.memory else (
        pathlib.Path(__file__).resolve().parent / f"memory_{args.name.lower()}.json"
    )
    runs_dir = pathlib.Path(args.runs_dir) if args.runs_dir else (
        pathlib.Path(__file__).resolve().parent / "runs"
    )
    memory = MemoryStore(mem_path, ttl_hours=args.memory_ttl)
    print(f"Connecting to {args.host}:{args.port} as {args.name} (memory={mem_path})...", flush=True)

    run_start_ts = time.monotonic()
    start_stats: dict = {}
    final_stats: dict = {}
    kills = 0
    deaths = 0
    llm_calls = 0
    commands_sent = 0
    steps_run = 0
    current_room: str | None = None

    client = TelnetClient(args.host, args.port)
    try:
        initial = login_tbamud(client, args.name, args.password, args.char_class)
        current_room, exits = parse_room(initial)
        if current_room:
            memory.ensure_room(current_room, exits)

        # Query initial score once for accurate episode telemetry.
        client.send("score")
        init_score = client.read_turn(debounce=0.35, max_wait=2.0).strip()
        if init_score:
            memory.data["latest_score"] = truncate(init_score)
            start_stats = parse_score_stats(init_score)
            final_stats = dict(start_stats)
        if current_room:
            start_stats["room"] = current_room
            final_stats["room"] = current_room

        history = collections.deque(maxlen=args.window)
        history.append((0, "<enter game>", truncate(initial)))

        last_output = initial
        turn = 1
        dark_idx = 0
        pending_actions: collections.deque[tuple[str, str]] = collections.deque()
        while args.turns == 0 or turn <= args.turns:
            if "Make your choice:" in last_output:
                print("[RESPAWN ->] 1", flush=True)
                client.send("1")
                respawn_out = client.read_turn(debounce=0.5, max_wait=4.0).strip()
                if respawn_out:
                    print(f"[SERVER]\n{respawn_out}\n", flush=True)
                    new_room, new_exits = parse_room(respawn_out)
                    if new_room:
                        current_room = new_room
                        memory.ensure_room(current_room, new_exits)
                    last_output = respawn_out
                    history.append((turn, "<respawn>", truncate(respawn_out)))
                continue

            if pending_actions:
                command, thought = pending_actions.popleft()
                note = ""
            elif args.policy == "script":
                if not script_queue:
                    break
                command = script_queue.popleft()
                thought = "(script policy)"
                note = ""
            elif args.policy == "random":
                room_exits = memory.data["rooms"].get(current_room or "", {}).get("exits", [])
                choices = room_exits or ["n", "s", "e", "w", "look", "score"]
                command = rng.choice(choices)
                thought = "(random policy)"
                note = ""
            elif not args.no_hybrid and not room_needs_llm(last_output, turn):
                command = choose_navigation_step(memory, current_room)
                thought = "(hybrid nav: empty room -> next unexplored)"
                note = ""
            else:
                parts = [
                    f"=== PINNED STATE (Turn {turn}) ===",
                    memory.format_pinned_context(current_room),
                    "",
                    f"=== RECENT HISTORY (Last {len(history)} turns) ===",
                ]
                for t, cmd, out in history:
                    parts.append(f"[Turn {t}] Command: {cmd}\nOutput:\n{out}\n---")
                parts.append("Choose your next single MUD command.")
                prompt = "\n".join(parts)

                llm_calls += 1
                try:
                    thought, command, note = ask_apfel(args.api_url, args.model, prompt, args.api_key)
                except (urllib.error.URLError, socket.timeout, TimeoutError, OSError, json.JSONDecodeError, KeyError) as exc:
                    print(f"[AI ERROR turn {turn}] {exc}. Falling back to 'look'.", flush=True)
                    thought, command, note = "API fallback", "look", ""

            if note:
                memory.add_note(note)

            command = command.replace("<", "").replace(">", "").strip() or "look"
            # Hard guard: never repeat a known-failed command, or (outside combat)
            # loop on 'look' or backtrack into an already-mapped neighbor.
            in_combat = is_in_combat(last_output)
            if current_room and current_room in memory.data["rooms"]:
                room_info = memory.data["rooms"][current_room]
                failed_norm = {f.lower() for f in room_info["failed"]}
                cmd_norm = DIR_ALIASES.get(command.lower(), command.lower())
                last_cmd = history[-1][1].lower() if history else ""
                is_look = cmd_norm == "l" or cmd_norm.startswith("look")
                last_is_look = last_cmd == "l" or last_cmd.startswith("look")
                same_look_repeat = is_look and last_is_look and (
                    cmd_norm == last_cmd or (cmd_norm in ("look", "l") and last_cmd in ("look", "l"))
                )
                repeated_look = (not in_combat) and same_look_repeat
                unexplored = [
                    e for e in room_info["exits"]
                    if e not in room_info["neighbors"] and e not in room_info["failed"]
                ]
                redundant_backtrack = (not in_combat) and bool(unexplored) and (cmd_norm in room_info["neighbors"])
                if command.lower() in failed_norm or cmd_norm in failed_norm or repeated_look or redundant_backtrack:
                    if unexplored:
                        pref = PREFERRED_EXPLORE.get(current_room)
                        command = pref if pref in unexplored else unexplored[0]
                    elif (hint := memory.next_step_to_unexplored(current_room)) is not None:
                        command = hint[0]
                    elif room_info["exits"]:
                        command = room_info["exits"][0]
                    else:
                        command = "look"
                    thought = f"(overrode '{cmd_norm}' -> '{command}')"
            elif current_room is None and not in_combat:
                cmd_norm = DIR_ALIASES.get(command.lower(), command.lower())
                last_cmd = history[-1][1].lower() if history else ""
                is_dark = "It is pitch black" in last_output
                if (is_dark and (cmd_norm == "l" or cmd_norm.startswith("look"))) or (
                    cmd_norm in ("look", "l") and last_cmd in ("look", "l")
                ):
                    recent_failed = {
                        DIR_ALIASES.get(c.lower(), c.lower())
                        for _, c, o in history
                        if "Alas, you cannot go that way" in o
                    }
                    dirs = ("n", "e", "s", "w", "u", "d")
                    for offset in range(len(dirs)):
                        d = dirs[(dark_idx + offset) % len(dirs)]
                        if d not in recent_failed:
                            dark_idx = (dark_idx + offset + 1) % len(dirs)
                            command = d
                            thought = f"(dark room search -> '{d}')"
                            break

            print(f"[TURN {turn}] thought: {thought}", flush=True)
            if note:
                print(f"[LEARNED] {note}", flush=True)
            print(f"[TURN {turn} ->] {command}", flush=True)
            client.send(command)
            commands_sent += 1
            steps_run = turn

            out = client.read_turn(debounce=0.45, max_wait=3.5).strip()
            if out:
                print(f"[SERVER]\n{out}\n", flush=True)
                cmd_lower = command.lower()
                final_stats.update(parse_score_stats(out))
                if cmd_lower.startswith("sc"):
                    memory.data["latest_score"] = truncate(out)

                new_room, new_exits = parse_room(out)
                if new_room:
                    move_dir = DIR_ALIASES.get(cmd_lower)
                    if move_dir:
                        memory.record_move(current_room, move_dir, new_room)
                    current_room = new_room
                    final_stats["room"] = current_room
                    memory.ensure_room(current_room, new_exits)
                elif "It is pitch black" in out:
                    move_dir = DIR_ALIASES.get(cmd_lower)
                    if move_dir and move_dir in REVERSE_DIR and "Alas, you cannot go that way" not in out:
                        rev = REVERSE_DIR[move_dir]
                        pending_actions.append((rev, f"(retreat from pitch-black room via '{rev}')"))
                    current_room = None

                if cmd_lower.startswith("consider ") and "Consider killing who?" not in out:
                    first_line = out.splitlines()[0].strip()
                    if first_line:
                        memory.add_note(f"{current_room or 'Unknown'}: {command} -> {first_line}")

                if "You receive" in out and "experience" in out.lower():
                    kills += 1
                    xp_line = next((l.strip() for l in out.splitlines() if "You receive" in l), "")
                    if xp_line:
                        memory.add_note(f"{current_room or 'Combat'}: {xp_line}")
                    if "R.I.P." in out:
                        pending_actions.append(("get all corpse", "(loot defeated mob)"))
                        pending_actions.append(("wear all", "(equip any looted gear)"))

                if "kill him!" in out.lower() and "You are dead!" not in out and not pending_actions:
                    if final_stats.get("hp", 20) > 6:
                        pending_actions.append(("kill monster", "(engage mob per 'Kill him!' cue)"))

                if "You are dead!" in out:
                    deaths += 1
                    memory.add_note(f"Died in {current_room or 'combat'} — avoid or prepare better.")

                if "This zone is above your recommended level" in out and new_room:
                    memory.add_note(f"Warning: {new_room} is above recommended level; retreat back toward Temple.")

                move_dir = DIR_ALIASES.get(cmd_lower)
                if move_dir and ("seems to be closed" in out or "is closed" in out):
                    open_cmd = f"open door {move_dir}"
                    failed_here = memory.data["rooms"].get(current_room, {}).get("failed", []) if current_room else []
                    if open_cmd not in failed_here:
                        pending_actions.append((open_cmd, f"(auto-open closed door '{move_dir}')"))
                        pending_actions.append((move_dir, f"(retry '{move_dir}' after opening door)"))
                    else:
                        memory.record_failure(current_room, move_dir)
                elif cmd_lower.startswith("open ") and any(err in out for err in (
                    "locked", "There is no", "There doesn't seem to be", "can't", "You see no"
                )):
                    memory.record_failure(current_room, command)
                    dir_part = cmd_lower.split()[-1] if " " in cmd_lower else ""
                    if dir_part in DIR_ALIASES:
                        memory.record_failure(current_room, DIR_ALIASES[dir_part])
                        pending_actions.clear()
                elif any(err in out for err in (
                    "Alas, you cannot go that way",
                    "You do not see that here",
                    "You see nothing special.",
                    "Read what?",
                    "Consider killing who?",
                    "They aren't here",
                    "blocks your way",
                    "Huh!",
                )):
                    memory.record_failure(current_room, command)

            memory.save()
            last_output = out
            history.append((turn, command, truncate(out or "(no output)")))
            if args.delay > 0:
                time.sleep(args.delay)
            turn += 1

        print(f"[AGENT] Reached max turns ({args.turns}). Saving and quitting...", flush=True)
        client.send("score")
        end_score = client.read_turn(debounce=0.35, max_wait=1.5).strip()
        if end_score:
            final_stats.update(parse_score_stats(end_score))
            memory.data["latest_score"] = truncate(end_score)
        client.send("save")
        client.read_turn(debounce=0.3, max_wait=1.0)
        client.send("quit")
        client.read_turn(debounce=0.3, max_wait=1.0)
    finally:
        wall_seconds = round(time.monotonic() - run_start_ts, 2)
        xp_gain = final_stats.get("xp", 0) - start_stats.get("xp", 0)
        gold_gain = final_stats.get("gold", 0) - start_stats.get("gold", 0)
        level_gain = final_stats.get("level", 1) - start_stats.get("level", 1)
        summary = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "name": args.name,
            "model": args.model,
            "hybrid": not args.no_hybrid,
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
            "rooms_known": len(memory.data["rooms"]),
            "wall_seconds": wall_seconds,
            "xp_per_min": round((xp_gain / wall_seconds) * 60.0, 2) if wall_seconds > 0 else 0.0,
        }
        runs_dir.mkdir(parents=True, exist_ok=True)
        with (runs_dir / "summaries.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary) + "\n")
        print(f"[TELEMETRY] xp_gain={xp_gain} gold_gain={gold_gain} kills={kills} deaths={deaths} wall={wall_seconds}s", flush=True)
        memory.save()
        client.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
