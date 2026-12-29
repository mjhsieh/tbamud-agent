"""Unit tests for deterministic natural-language goal parsing."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from mud_lib.goals import GoalSpec, parse_goal
from mud_lib.memory import MemoryStore


class TestGoals(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
