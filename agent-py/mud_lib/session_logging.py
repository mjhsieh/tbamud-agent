"""Logging, rotation, hot-reload, and version helpers for MudSession."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import pathlib
import subprocess
import time
from typing import Any

from mud_lib import advisor as _advisor_mod
from mud_lib import guards as _guards_mod
from mud_lib import llm as _llm_mod
from mud_lib import policy as _policy_mod
from mud_lib import prompt as _prompt_mod
from mud_lib import skills as _skills_mod

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = AGENT_DIR.parent.resolve()

DEFAULT_MAX_LOG_BYTES = 256 * 1024
DEFAULT_LOG_BACKUPS = 5
DEFAULT_MAX_JSONL_BYTES = 1024 * 1024
DEFAULT_JSONL_BACKUPS = 3

_MODULE_MTIMES: dict[str, float] = {}


def rotate_file_if_needed(path: pathlib.Path, max_bytes: int, backups: int = 3) -> None:
    """Rotate `path` to `.1`..`.backups` when its size reaches `max_bytes`."""
    if max_bytes <= 0 or not path.exists() or path.stat().st_size < max_bytes:
        return
    if backups <= 0:
        path.unlink()
        return
    for idx in range(backups - 1, 0, -1):
        src = path.parent / f"{path.name}.{idx}"
        dst = path.parent / f"{path.name}.{idx + 1}"
        if src.exists():
            src.replace(dst)
    path.replace(path.parent / f"{path.name}.1")


def classify_guard_intervention(thought: str) -> str | None:
    """Classify a logged turn thought as 'bypass', 'blocked', 'translated', or None (clean LLM)."""
    t = (thought or "").strip()
    if t.startswith(("(guardrail:", "(hint-only:")):
        return "bypass"
    if t.startswith("(blocked "):
        return "blocked"
    if t.startswith("(translated "):
        return "translated"
    return None


def compute_guard_intervention_stats(rows: list[dict] | Any) -> dict[str, Any]:
    """Compute guard intervention rate per 100 LLM-invoked turns from gameplay rows."""
    llm_turns = 0
    blocked_turns = 0
    translated_turns = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = classify_guard_intervention(str(row.get("thought", "")))
        if kind == "bypass":
            continue
        llm_turns += 1
        if kind == "blocked":
            blocked_turns += 1
        elif kind == "translated":
            translated_turns += 1
    interventions = blocked_turns + translated_turns
    rate = round((interventions / llm_turns) * 100.0, 2) if llm_turns > 0 else 0.0
    return {
        "llm_turns": llm_turns,
        "blocked_turns": blocked_turns,
        "translated_turns": translated_turns,
        "guard_interventions": interventions,
        "guard_intervention_rate": rate,
    }


def _reload_if_changed() -> list[str]:
    """Hot-reload mud_lib.llm / mud_lib.skills / mud_lib.policy when their source files change on disk."""
    reloaded: list[str] = []
    dep_reloaded = False
    for mod in (_llm_mod, _advisor_mod, _skills_mod, _guards_mod, _prompt_mod, _policy_mod):
        path = getattr(mod, "__file__", None)
        if not path:
            continue
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        prev = _MODULE_MTIMES.get(path)
        if prev is None:
            _MODULE_MTIMES[path] = mtime
        elif mtime != prev or (mod is _policy_mod and dep_reloaded):
            importlib.reload(mod)
            _MODULE_MTIMES[path] = mtime
            reloaded.append(mod.__name__)
            if mod in (_llm_mod, _skills_mod, _guards_mod, _prompt_mod):
                dep_reloaded = True
    if _skills_mod.SKILLS_DIR.is_dir():
        skills_changed = False
        for json_path in sorted(_skills_mod.SKILLS_DIR.glob("*.json")):
            key = str(json_path)
            try:
                mtime = os.path.getmtime(json_path)
            except OSError:
                continue
            prev = _MODULE_MTIMES.get(key)
            if prev is None:
                _MODULE_MTIMES[key] = mtime
            elif mtime != prev:
                _MODULE_MTIMES[key] = mtime
                skills_changed = True
        if skills_changed:
            _skills_mod.DEFAULT_SKILLS = _skills_mod.load_skills_from_dir()
            importlib.reload(_policy_mod)
            reloaded.append("skills/*.json")
    return reloaded


def _get_code_version(repo_root: pathlib.Path = REPO_ROOT) -> str:
    """Return short git HEAD sha, plus a diff digest if agent-py has local edits."""
    try:
        head = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        sha = head.stdout.strip() if head.returncode == 0 else ""
        if not sha:
            return "unknown"
        diff = subprocess.run(
            ["git", "-C", str(repo_root), "diff", "HEAD", "--", "agent-py"],
            capture_output=True,
            timeout=2,
            check=False,
        )
        if diff.returncode == 0 and diff.stdout:
            digest = hashlib.sha256(diff.stdout).hexdigest()[:8]
            return f"{sha}-dirty-{digest}"
        return sha
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class SessionLoggingMixin:
    """Live transcript, JSONL step logging, and override queue helpers for MudSession."""

    def _live_log_version(self) -> str | None:
        if not self.live_log.exists():
            return None
        try:
            with self.live_log.open("r", encoding="utf-8", errors="replace") as fh:
                first_line = fh.readline().strip()
        except OSError:
            return None
        prefix = "# version: "
        return first_line[len(prefix) :] if first_line.startswith(prefix) else ""

    def _rotate_live_log(self) -> None:
        if not self.live_log.exists():
            return
        if self.log_backups <= 0:
            self.live_log.unlink()
            return
        for idx in range(self.log_backups - 1, 0, -1):
            src = self.runs_dir / f"{self.live_log.name}.{idx}"
            dst = self.runs_dir / f"{self.live_log.name}.{idx + 1}"
            if src.exists():
                src.replace(dst)
        self.live_log.replace(self.runs_dir / f"{self.live_log.name}.1")

    def _rotate_live_log_if_needed(self) -> None:
        if not self.live_log.exists() or self.live_log.stat().st_size == 0:
            return
        log_version = self._live_log_version()
        version_changed = bool(self.code_version) and log_version != self.code_version
        size_exceeded = self.max_log_bytes > 0 and self.live_log.stat().st_size >= self.max_log_bytes
        if version_changed or size_exceeded:
            self._rotate_live_log()

    def log_live(self, text: str) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._rotate_live_log_if_needed()
        needs_header = not self.live_log.exists() or self.live_log.stat().st_size == 0
        ts = time.strftime("%H:%M:%S")
        with self.live_log.open("a", encoding="utf-8") as fh:
            if needs_header and self.code_version:
                fh.write(f"# version: {self.code_version}\n")
            for line in text.rstrip("\n").splitlines():
                fh.write(f"[{ts}] {line}\n")
            fh.write("\n")

    def log_gameplay_step(self, record: dict[str, Any]) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        rotate_file_if_needed(self.gameplay_log, self.max_jsonl_bytes, self.jsonl_backups)
        with self.gameplay_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _pop_override_command(self) -> str | None:
        if not self.override_queue.exists():
            return None
        try:
            lines = [ln.strip() for ln in self.override_queue.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if not lines:
                self.override_queue.unlink(missing_ok=True)
                return None
            cmd, rest = lines[0], lines[1:]
            if rest:
                tmp = self.override_queue.with_name(self.override_queue.name + ".tmp")
                tmp.write_text("\n".join(rest) + "\n", encoding="utf-8")
                os.replace(tmp, self.override_queue)
            else:
                self.override_queue.unlink(missing_ok=True)
            return cmd
        except OSError:
            return None
