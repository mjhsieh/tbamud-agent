"""Unit tests for deterministic natural-language goal parsing."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from mud_lib.goals import GoalSpec, format_goal_spec, parse_goal, resolve_goal_targets
from mud_lib.memory import MemoryStore
from test_support import HarnessTestCase


class TestGoals(HarnessTestCase):
    def test_parse_zone_and_action_goals(self) -> None:
        g1 = parse_goal("go hunt in the newbie zone")
        self.assertEqual(g1.mode, "hunt")
        self.assertEqual(g1.target_zone, "The Plains")

        g2 = parse_goal("explore haon dor")
        self.assertEqual(g2.mode, "explore")
        self.assertEqual(g2.target_zone, "Haon-Dor")

        g3 = parse_goal("buy a long sword")
        self.assertEqual(g3.mode, "shop")
        self.assertEqual(g3.target_item, "long sword")

        g4 = parse_goal("hunt for gears")
        self.assertEqual(g4.mode, "gear")

        g5 = parse_goal("deposit gold at the bank")
        self.assertEqual(g5.mode, "bank")

        g6 = parse_goal("rest and recover")
        self.assertEqual(g6.mode, "recover")

        g7 = parse_goal("   ")
        self.assertEqual(g7, GoalSpec(raw="", mode="unknown"))

    def test_parse_goal_matches_memory_rooms_and_zone_cards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = MemoryStore(pathlib.Path(tmp) / "mem.json")
            mem.ensure_room("The Armory | Armor Shop [n]", ["n"])
            mem.upsert_zone_card("gnome_village", name="Gnome Village", levels="5-15", keywords=["gnome"])

            g_room = parse_goal("go to The Armory", memory=mem)
            self.assertEqual(g_room.mode, "shop")
            self.assertEqual(g_room.target_room, "The Armory | Armor Shop [n]")

            g_zone = parse_goal("visit the gnome village", memory=mem)
            self.assertEqual(g_zone.mode, "explore")
            self.assertEqual(g_zone.target_zone, "Gnome Village")

    def test_resolve_goal_targets_prompt_and_hint_suppression(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.gold = 150
            s.memory.ensure_room("Market Square [n,e,s,w]", ["n", "e", "s", "w"])
            s.memory.ensure_room("The Armory [n]", ["n"])
            s.memory.ensure_room("The Weapon Shop [s]", ["s"])
            s.memory.record_move("Market Square [n,e,s,w]", "e", "The Armory [n]")
            s.memory.record_move("The Armory [n]", "w", "Market Square [n,e,s,w]")
            s.memory.record_move("Market Square [n,e,s,w]", "n", "The Weapon Shop [s]")
            s.current_room = "Market Square [n,e,s,w]"

            spec = parse_goal("hunt for gears", memory=s.memory)
            self.assertEqual(resolve_goal_targets(spec, s), ["The Armory", "The Weapon Shop"])
            gline = format_goal_spec(spec, s)
            self.assertIn("mode=gear", gline)
            self.assertIn("goto_options=The Armory, The Weapon Shop", gline)

            prompt = s._build_apfel_prompt("hunt for gears", [])
            self.assertIn("GOAL_SPEC: mode=gear", prompt)
            # Suppresses lowest-priority random 'Leave room' hint when GOAL_SPEC has reachable targets
            self.assertIsNone(s._prioritized_hint([], None, {"hp": 90, "mv": 90}, [], goal="hunt for gears"))


if __name__ == "__main__":
    unittest.main()
