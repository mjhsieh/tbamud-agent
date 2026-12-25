"""Deterministic dynamic few-shot retrieval from clean positive-outcome gameplay logs."""

from __future__ import annotations

import json
import pathlib
import re
from typing import Any, Iterable

_SKIP_THOUGHT_PREFIXES = (
    "(guardrail:",
    "(hint-only:",
    "(blocked ",
    "(translated ",
    "api fallback",
    "dashboard manual override",
    "(random",
    "(script",
)

_BAD_OUTPUT_MARKERS = (
    "alas, you cannot go",
    "huh!?",
    "not a container",
    "do not see that here",
    "you do not see",
    "you are dead!",
    "you don't seem to have",
    "it is pitch black",
    "sorry, but you cannot do that here",
)

_TOKEN_RE = re.compile(r"[a-z]{3,}")
_STOPWORDS = frozenset({"the", "and", "you", "are", "here", "from", "with", "that", "this", "use", "hint"})


def _room_title(room: str | None) -> str:
    if not room:
        return "unknown"
    return room.split(" | ", 1)[0].split(" [", 1)[0].strip().lower() or "unknown"


def _hint_kind(hint: str | None) -> str:
    low = (hint or "").lower()
    if "get all corpse" in low or "loot" in low:
        return "loot"
    if "sac " in low:
        return "sac"
    if "kill " in low:
        return "kill"
    if "consider " in low:
        return "consider"
    if "get coins" in low:
        return "coins"
    if any(k in low for k in ("explore exit", "follow path", "leave room", "goto ")):
        return "move"
    if any(k in low for k in ("recover", "drink ", "eat ", "wait", "wake", "stand")):
        return "recover"
    return "none"


def _tokens(text: str) -> set[str]:
    return {w for w in _TOKEN_RE.findall(text.lower()) if w not in _STOPWORDS}


class FewShotIndex:
    """In-memory index of clean non-guardrail positive-outcome (situation -> cmd) examples."""

    def __init__(self, entries: list[dict[str, Any]] | None = None) -> None:
        self.entries: list[dict[str, Any]] = entries or []

    @classmethod
    def from_rows(cls, rows: Iterable[dict[str, Any]], max_entries: int = 200) -> "FewShotIndex":
        entries: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        prev_room: str | None = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("death"):
                prev_room = row.get("room_after") or row.get("room")
                continue
            thought = str(row.get("thought", "")).strip()
            cmd = str(row.get("cmd", "")).strip()
            if not cmd or thought.lower().startswith(_SKIP_THOUGHT_PREFIXES):
                prev_room = row.get("room_after") or row.get("room")
                continue
            out = str(row.get("output", ""))
            low_out = out.lower()
            if any(b in low_out for b in _BAD_OUTPUT_MARKERS):
                prev_room = row.get("room_after") or row.get("room")
                continue
            room = row.get("room")
            room_after = row.get("room_after")
            moved_new = bool(room and room_after and room != room_after and room_after != prev_room)
            good = (
                "you receive" in low_out
                or "you get " in low_out
                or "sacrifice the corpse" in low_out
                or "you eat " in low_out
                or "you drink " in low_out
                or "you wear " in low_out
                or "you wield " in low_out
                or moved_new
            )
            prev_room = room_after or room
            if not good:
                continue
            title = _room_title(room)
            hint = row.get("hint")
            hkind = _hint_kind(hint)
            in_combat = "in combat" in (hint or "").lower() or "hits you" in low_out or "you pierce" in low_out
            dedupe_key = (title, hkind, cmd.lower())
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            tag = "combat" if in_combat else hkind
            line = f"{title[:24]} ({tag}) -> {cmd}"
            if len(line) > 65:
                line = line[:62] + "..."
            entries.append({
                "title": title,
                "hint_kind": hkind,
                "in_combat": in_combat,
                "tokens": _tokens(f"{title} {hint or ''} {out[:160]}"),
                "line": line,
            })
            if len(entries) >= max_entries:
                break
        return cls(entries)

    @classmethod
    def from_runs_dir(cls, runs_dir: pathlib.Path | None, max_entries: int = 200) -> "FewShotIndex":
        if not runs_dir or not runs_dir.is_dir():
            return cls([])
        rows: list[dict[str, Any]] = []
        gp = runs_dir / "gameplay.jsonl"
        if gp.is_file():
            for ln in gp.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.strip():
                    try:
                        rows.append(json.loads(ln))
                    except json.JSONDecodeError:
                        continue
        return cls.from_rows(rows, max_entries=max_entries)

    def retrieve(
        self,
        room: str | None,
        hint_line: str | None,
        in_combat: bool,
        last_output: str,
        limit: int = 2,
    ) -> list[str]:
        """Deterministically score and return top `limit` compact `state -> cmd` lines."""
        if not self.entries or limit <= 0:
            return []
        title = _room_title(room)
        hkind = _hint_kind(hint_line)
        q_tokens = _tokens(f"{title} {hint_line or ''} {last_output[:160]}")
        scored: list[tuple[int, str]] = []
        for entry in self.entries:
            score = 0
            if entry["title"] == title:
                score += 4
            if entry["hint_kind"] == hkind:
                score += 3
            if entry["in_combat"] == in_combat:
                score += 2
            score += min(3, len(q_tokens & entry["tokens"]))
            if score > 0:
                scored.append((score, entry["line"]))
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        return [line for _, line in scored[:limit]]
