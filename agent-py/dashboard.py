#!/usr/bin/env python3
"""Read-only local web dashboard for tbaMUD memory map and live.log tail.

Stdlib only. Run:
    python3 agent-py/dashboard.py
Then open http://127.0.0.1:8787
"""

from __future__ import annotations

import argparse
import collections
import http.server
import json
import pathlib
import re
import urllib.parse
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_MEMORY = HERE / "memory_agy.json"
DEFAULT_LOG = HERE / "runs" / "live.log"

DIR_DELTAS: dict[str, tuple[int, int, int]] = {
    "n": (0, -1, 0),
    "s": (0, 1, 0),
    "e": (1, 0, 0),
    "w": (-1, 0, 0),
    "u": (0, 0, 1),
    "d": (0, 0, -1),
}

LANDMARK_KEYWORDS = ("temple", "bakery", "weapon shop", "pet shop", "donation", "general store", "armory", "magic shop")

HTML_PAGE = (HERE / "static" / "dashboard.html").read_text(encoding="utf-8")


def _tail_log(log_path: pathlib.Path, max_lines: int = 160) -> tuple[str, list[str]]:
    if not log_path.exists():
        return "missing", []
    version = "unknown"
    tail: collections.deque[str] = collections.deque(maxlen=max_lines)
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, raw in enumerate(fh):
                line = raw.rstrip("\n")
                if idx == 0 and line.startswith("# version: "):
                    version = line[len("# version: "):]
                tail.append(line)
    except OSError:
        return "error", []
    return version, list(tail)


def _infer_current_room(rooms: dict[str, Any], log_lines: list[str]) -> str | None:
    for line in reversed(log_lines):
        m = re.search(r"->\s+(.+?\[[^\]]+\])", line)
        if m and m.group(1).strip() in rooms:
            return m.group(1).strip()
        m2 = re.search(r"Arrived at\s+(.+?\[[^\]]+\])", line)
        if m2 and m2.group(1).strip() in rooms:
            return m2.group(1).strip()
    if not rooms:
        return None
    return max(rooms.items(), key=lambda kv: float(kv[1].get("updated_at", 0.0)))[0]


def _infer_latest_block(log_lines: list[str], header: str) -> str:
    """Scan live.log backwards for the most recent server block containing `header`."""
    for idx in range(len(log_lines) - 1, -1, -1):
        if header not in log_lines[idx]:
            continue
        start = idx
        while start > 0 and not re.match(r"^\[\d{2}:\d{2}:\d{2}\]\s+\[SERVER\]", log_lines[start]):
            start -= 1
        end = idx + 1
        while end < len(log_lines) and not re.match(r"^\[\d{2}:\d{2}:\d{2}\]\s+\[(?:APFEL|CMD|===|WAIT)", log_lines[end]):
            end += 1
        cleaned = [re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*(?:\[SERVER\]\s*)?", "", l) for l in log_lines[start:end]]
        return "\n".join(l for l in cleaned if l or cleaned.index(l) > 0).strip()
    return ""


def _load_recent_runs(summaries_path: pathlib.Path, limit: int = 10) -> list[dict[str, Any]]:
    if not summaries_path.exists():
        return []
    rows: collections.deque[dict[str, Any]] = collections.deque(maxlen=limit)
    try:
        with summaries_path.open("r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return list(rows)


def load_dashboard_state(memory_path: pathlib.Path, log_path: pathlib.Path) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if memory_path.exists():
        try:
            data = json.loads(memory_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
    rooms = data.get("rooms", {}) if isinstance(data, dict) else {}
    version, log_lines = _tail_log(log_path)
    current_room = _infer_current_room(rooms, log_lines)
    return {
        "version": version,
        "room_count": len(rooms),
        "current_room": current_room,
        "rooms": rooms,
        "score": data.get("latest_score", ""),
        "equipment": data.get("latest_equipment") or _infer_latest_block(log_lines, "You are using:"),
        "inventory": data.get("latest_inventory") or _infer_latest_block(log_lines, "You are carrying:"),
        "mob_consider": data.get("mob_consider", {}),
        "mob_xp": data.get("mob_xp", {}),
        "mob_yield": data.get("mob_yield", {}),
        "deaths": data.get("deaths", [])[-5:],
        "recent_runs": _load_recent_runs(log_path.parent / "summaries.jsonl", limit=10),
        "log_lines": log_lines,
    }


def make_handler(memory_path: pathlib.Path, log_path: pathlib.Path):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path == "/" or path == "/index.html":
                body = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/api/state":
                payload = json.dumps(load_dashboard_state(memory_path, log_path)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            if path != "/api/override":
                self.send_response(404)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                cmd = str(body.get("command", "")).strip()
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
                self.send_response(400)
                self.end_headers()
                return
            if not cmd or "\n" in cmd or "\r" in cmd:
                self.send_response(400)
                self.end_headers()
                return
            queue_path = log_path.parent / "override.queue"
            queue_path.parent.mkdir(parents=True, exist_ok=True)
            with queue_path.open("a", encoding="utf-8") as fh:
                fh.write(cmd + "\n")
            resp = json.dumps({"ok": True, "queued": cmd}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Local web dashboard for tbaMUD agent map and live.log")
    parser.add_argument("--memory", type=pathlib.Path, default=DEFAULT_MEMORY)
    parser.add_argument("--log", type=pathlib.Path, default=DEFAULT_LOG)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()

    server = http.server.ThreadingHTTPServer((args.host, args.port), make_handler(args.memory, args.log))
    print(f"Dashboard running at http://{args.host}:{args.port} (memory={args.memory}, log={args.log})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
