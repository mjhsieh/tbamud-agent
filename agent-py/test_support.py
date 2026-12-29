"""Shared test doubles and helpers for agent-py unit test modules."""

from __future__ import annotations

import pathlib
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib import MemoryStore  # noqa: E402
from mud_mcp import MudSession  # noqa: E402


class FakeClient:
    """Minimal TelnetClient stand-in for testing MudSession without a socket."""

    def __init__(self, responses: list[str] | None = None):
        self.sent: list[str] = []
        self._responses = list(responses or [])

    def send(self, line: str) -> None:
        self.sent.append(line)

    def read_turn(self, debounce: float = 0.45, max_wait: float = 4.0) -> str:
        return self._responses.pop(0) if self._responses else ""

    def close(self) -> None:
        pass


class HarnessTestCase(unittest.TestCase):
    """Base TestCase providing `_make_session`."""

    def _make_session(self, tmp: str, responses: list[str] | None = None) -> MudSession:
        s = MudSession(runs_dir=pathlib.Path(tmp) / "runs", apfel_cli=True)
        s.memory = MemoryStore(pathlib.Path(tmp) / "mem.json")
        s.client = FakeClient(responses)
        s.current_room = "A Nexus [e,n,s,w]"
        s.memory.ensure_room(s.current_room, ["n", "e", "s", "w"])
        return s
