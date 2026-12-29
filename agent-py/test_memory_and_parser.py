#!/usr/bin/env python3
"""Unit and replay tests for mud_agent.py and mud_mcp.py."""

from __future__ import annotations

import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib import MemoryStore, TelnetClient, is_in_combat, login_tbamud, parse_room, parse_room_details, parse_score_stats, parse_zones, strip_telnet_iac  # noqa: E402
from mud_mcp import MudSession, SUPPORTED_PROTOCOL_VERSION, handle_request  # noqa: E402
from test_support import FakeClient, HarnessTestCase  # noqa: E402


class TestMemoryAndParser(HarnessTestCase):
    def test_parse_room_disambiguates_same_title(self) -> None:
        r1, ex1 = parse_room("Main Street\n   You are on the main street passing through the City of Midgaard.\n[ Exits: n e s w ]")
        r2, ex2 = parse_room("Main Street\n   You are on the main street crossing through town.\n[ Exits: n e s w ]")
        self.assertEqual(ex1, ["n", "e", "s", "w"])
        self.assertEqual(ex2, ["n", "e", "s", "w"])
        self.assertNotEqual(r1, r2)

    def test_parse_room_details_fingerprints_full_description(self) -> None:
        road1 = (
            "A Road Through The Plains\n"
            "   You are on a dust covered east-west road crossing the grassy plains between\n"
            "Midgaard the forest of Haon-Dor.\n"
            "[ Exits: e w ]"
        )
        road2 = (
            "A Road Through The Plains\n"
            "   You are on a dust covered east-west road through the western plains.  An\n"
            "occasional hunter or adventurer can be seen.\n"
            "[ Exits: e w ]"
        )
        road3 = (
            "A Road Through The Plains\n"
            "   You are on a dust covered east-west road through the western plains.  An\n"
            "occasional hunter or adventurer can be seen, heading home.\n"
            "[ Exits: e w ]"
        )
        k1, ex1, fp1 = parse_room_details(road1)
        k2, ex2, fp2 = parse_room_details(road2)
        k3, ex3, fp3 = parse_room_details(road3)
        # Same title/prefix/exits => same base key, but distinct description fingerprints.
        self.assertEqual(k1, k2)
        self.assertEqual(k2, k3)
        self.assertEqual(ex1, ["e", "w"])
        self.assertEqual(ex2, ["e", "w"])
        self.assertEqual(ex3, ["e", "w"])
        self.assertEqual(len({fp1, fp2, fp3}), 3)
        # Identical room text (even from a different visit) has a stable fingerprint.
        k_again, _, fp_again = parse_room_details(road1)
        self.assertEqual((k_again, fp_again), (k1, fp1))

    def test_is_in_combat_avoids_false_positives(self) -> None:
        self.assertTrue(is_in_combat("You pierce the creepy crawler hard."))
        self.assertTrue(is_in_combat("The newbie monster tickles you as he hits you."))
        self.assertFalse(is_in_combat("You try to open the door."))
        self.assertFalse(is_in_combat("You hit upon a clever idea."))

    def test_memory_prunes_asymmetric_reverse_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "mem.json"
            m = MemoryStore(p)
            m.ensure_room("Temple [d,n]", ["n", "d"])
            m.ensure_room("Temple Square [e,n,s,w]", ["n", "s", "e", "w"])
            m.record_move("Temple [d,n]", "d", "Temple Square [e,n,s,w]")
            m.record_move("Temple Square [e,n,s,w]", "u", "Temple [d,n]")  # bogus asymmetric edge
            m.save()

            reloaded = MemoryStore(p)
            self.assertNotIn("u", reloaded.data["rooms"]["Temple Square [e,n,s,w]"]["neighbors"])

    def test_strip_telnet_iac_across_split_recv(self) -> None:
        state = {"in_sb": False, "sb_iac": False, "pending_iac": False, "iac_skip": 0}
        c1 = strip_telnet_iac(b"Hello\xff", state)
        c2 = strip_telnet_iac(b"\xfb\x01World\xff\xfa\x18\x00", state)
        c3 = strip_telnet_iac(b"\xff\xf0!", state)
        self.assertEqual(c1 + c2 + c3, b"HelloWorld!")

    def test_goto_unknown_room_does_not_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            out = s.goto("nonexistent room")
            self.assertIn("No mapped path found", out)
            self.assertEqual(s.client.sent, [])

    def test_recover_detects_and_eats_carried_mushroom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inventory = "You are carrying:\nthe teleporter\na hollow log\n( 2) a mushroom\n\n90H 100M 24V >"
            s = self._make_session(tmp, [
                inventory,
                inventory,
                "You eat a mushroom.\nYou are no longer hungry.\n90H 100M 24V >",
            ])
            s.act("inventory")
            self.assertEqual(s.food_status, "yes")
            s.hungry = True
            s.recover()
            self.assertEqual(s.client.sent, ["inventory", "inventory", "eat mushroom"])
            self.assertFalse(s.hungry)

    def test_parse_score_stats_extracts_movement(self) -> None:
        score = "You have 34(45) hit, 100(100) mana and 81(87) movement points."
        self.assertEqual(parse_score_stats(score)["mv"], 81)
        self.assertEqual(parse_score_stats(score)["max_mv"], 87)
        self.assertEqual(parse_score_stats("12H 100M 10V >")["mv"], 10)

    def test_parse_zones_and_recommend_zone(self) -> None:
        sample = "  74 Newbie GRAVEyard                   -- Jojen                       3- 5\n"
        zones = parse_zones(sample)
        self.assertEqual(len(zones), 1)
        self.assertEqual(zones[0]["keyword"], "grave")
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [sample])
            s.act("help zones")
            self.assertEqual(s.memory.recommend_zone(3)["keyword"], "grave")
            self.assertIsNone(s.memory.recommend_zone(1))

    def test_goto_disconnected_room_without_temple_path_does_not_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.ensure_room("Isolated Island [n]", ["n"])
            out = s.goto("Isolated Island")
            self.assertIn("No mapped path found", out)
            self.assertEqual(s.client.sent, [])

    def test_goto_recall_requires_teleporter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temple_key = "The Temple Of Midgaard | Marble. [n,s]"
            s = self._make_session(tmp, [
                "You recall to safety.\nThe Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\n90H 100M 80V >",
                "The Bakery\n   Bread.\n[ Exits: s ]\n90H 100M 70V >",
            ])
            s.memory.ensure_room(temple_key, ["n", "s"])
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move(temple_key, "s", "The Bakery [s]")
            s.memory.ensure_room("Isolated Island [n]", ["n"])
            # Without teleporter goto refuses to recall
            out = s.goto("The Bakery")
            self.assertIn("No mapped path found", out)
            self.assertEqual(s.client.sent, [])
            # With teleporter goto recalls to the temple then walks the mapped path
            s.has_teleporter = True
            out = s.goto("The Bakery")
            self.assertEqual(s.client.sent, ["recall", "s"])
            self.assertIn("The Bakery", out)

    def test_recovery_treats_bakery_reachable_via_recall_with_teleporter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            temple_key = "The Temple Of Midgaard | Marble. [n,s]"
            s = self._make_session(tmp, [
                "You recall to safety.\nThe Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\n90H 100M 80V >",
                "The Bakery\n   Bread.\n[ Exits: s ]\n90H 100M 70V >",
                "You buy 2 danish.\n90H 100M 70V >",
                "You eat a danish.\nYou are no longer hungry.\n90H 100M 70V >",
            ])
            s.memory.ensure_room(temple_key, ["n", "s"])
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move(temple_key, "s", "The Bakery [s]")
            s.hungry = True
            s.food_status = "none"
            s.gold = 100

            self.assertFalse(s._can_reach_room("bakery"))
            self.assertIsNone(s._recovery_hint())

            s.has_teleporter = True
            self.assertTrue(s._can_reach_room("bakery"))
            self.assertEqual(s._recovery_hint(), "Solve hunger -> use 'recover'")

            out = s.recover()
            self.assertEqual(s.client.sent, ["recall", "s", "buy 2 danish", "eat danish"])
            self.assertFalse(s.hungry)
            self.assertIn("Recovered", out)

    def test_teleporter_tracking_and_failed_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are carrying:\n  the teleporter\n  a danish pastry\n\n90H 100M 90V >",
                "You recall to safety.\nThe Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\n90H 100M 80V >",
                "Huh!?!\n90H 100M 80V >",
                "You are carrying:\n  Nothing.\n\n90H 100M 80V >",
            ])
            self.assertFalse(s.has_teleporter)
            s.act("inventory")
            self.assertTrue(s.has_teleporter)
            s.act("recall")
            self.assertTrue(s.has_teleporter)
            self.assertEqual(s.current_room, "The Temple Of Midgaard | Marble. [n,s]")
            s.has_teleporter = True
            s.act("recall")
            self.assertFalse(s.has_teleporter)
            s.has_teleporter = True
            s.act("inventory")
            self.assertFalse(s.has_teleporter)

    def test_llm_recall_blocked_without_teleporter(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >",
            ])
            s.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("use recall", "recall", "")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertNotIn("recall", s.client.sent)
            self.assertIn("blocked teleporter cmd", out)

            s2 = self._make_session(tmp, [
                "You recall to safety.\nThe Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\n100H 100M 90V >",
            ])
            s2.has_teleporter = True
            s2.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("use recall", "recall", "")):
                s2.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("recall", s2.client.sent)

    def test_high_zone_retreat_uses_recall_only_with_teleporter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.level = 1
            s.memory.upsert_zone_card("chessboard", name="Chessboard", levels="15-25", keywords=["white square", "chessboard"])
            s.memory.ensure_room("The Temple Square [n,e,s,w]", ["n", "e", "s", "w"])
            s.memory.ensure_room("A White Square [e,s,w]", ["e", "s", "w"])
            s.memory.record_move("The Temple Square [n,e,s,w]", "n", "A White Square [e,s,w]")
            s.memory.record_move("A White Square [e,s,w]", "s", "The Temple Square [n,e,s,w]")
            s.current_room = "A White Square [e,s,w]"
            s.last_move_dir = ""
            s.has_teleporter = True
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 20, "mv": 80}, []),
                "Zone Chessboard (15-25) too high for L1 -> use 'recall'",
            )
            # Without teleporter: fall back to a mapped goto instead of sending an unusable recall
            s.has_teleporter = False
            hint = s._prioritized_hint([], None, {"hp": 20, "mv": 80}, [])
            self.assertEqual(hint, "Zone Chessboard (15-25) too high for L1 -> use 'goto The Temple Square'")
            s.memory.data["rooms"]["A White Square [e,s,w]"]["failed"] = ["w"]
            s.memory.data["rooms"]["A White Square [e,s,w]"]["neighbors"] = {}
            s.memory.data["rooms"]["A White Square [e,s,w]"]["exits"] = ["e", "s", "w"]
            hint2 = s._prioritized_hint([], None, {"hp": 20, "mv": 80}, [])
            self.assertNotIn("recall", (hint2 or "").lower())

    def test_east_gate_closed_recipe_requires_teleporter(self) -> None:
        from mud_lib.skills import DEFAULT_SKILLS, SkillContext
        recipe = next(sk for sk in DEFAULT_SKILLS.skills if sk.name == "east_gate_closed")
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.current_room = "Outside The East Gate Of Midgaard [e,w]"
            ctx = SkillContext(lower="the gate seems to be closed.", in_combat=False, stats={}, failed=[])
            s.has_teleporter = False
            self.assertIsNone(recipe.hint(s, ctx))
            s.has_teleporter = True
            self.assertEqual(recipe.hint(s, ctx), "Gate locked at night -> use 'recall'")

    def test_find_path_prefers_exact_title_over_substring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.ensure_room("The Temple Square | Square [n,s]", ["n", "s"])
            s.memory.ensure_room("The Temple Of Midgaard | Temple [d,n]", ["d", "n"])
            s.memory.record_move("The Temple Square | Square [n,s]", "n", "The Temple Of Midgaard | Temple [d,n]")
            found = s.memory.find_path("The Temple Square | Square [n,s]", "The Temple Of Midgaard")
            self.assertEqual(found, ("The Temple Of Midgaard | Temple [d,n]", ["n"]))

    def test_find_path_skips_failed_edges_and_record_move_clears_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            outside = "Outside The West Gate Of Midgaard [e,w]"
            inside = "Inside The West Gate Of Midgaard [e,s,w]"
            s.memory.ensure_room(outside, ["e", "w"])
            s.memory.ensure_room(inside, ["e", "w"])
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move(outside, "e", inside)
            s.memory.record_move(inside, "w", "The Bakery [s]")
            self.assertEqual(s.memory.find_path(outside, "The Bakery"), ("The Bakery [s]", ["e", "w"]))

            # Failed direction (including alias) blocks BFS and reachability
            s.memory.record_failure(outside, "east")
            self.assertIsNone(s.memory.find_path(outside, "The Bakery"))
            s.current_room = outside
            self.assertFalse(s._can_reach_room("bakery"))

            # Successful move clears the failed direction again
            s.memory.record_move(outside, "e", inside)
            self.assertEqual(s.memory.find_path(outside, "The Bakery"), ("The Bakery [s]", ["e", "w"]))

            # Gate opening from the other side clears failed moves, keeping non-move failures
            s.memory.record_failure(outside, "e")
            s.memory.record_failure(outside, "eat pie")
            s.client = FakeClient(["The gate is opened from the other side.\n90H 100M 10V >"])
            s.act("wait")
            failed = s.memory.data["rooms"][outside]["failed"]
            self.assertNotIn("e", failed)
            self.assertIn("eat pie", failed)

    def test_memory_store_keeps_rooms_without_ttl_and_recovers_from_bak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "mem.json"
            m = MemoryStore(p)
            m.ensure_room("The Bakery [e]", ["e"])
            m.data["rooms"]["The Bakery [e]"]["updated_at"] = 1.0
            m.save()
            m.ensure_room("Temple Square [n,s]", ["n", "s"])
            m.save()

            reloaded = MemoryStore(p)
            self.assertIn("The Bakery [e]", reloaded.data["rooms"])

            p.write_text("{corrupt json", encoding="utf-8")
            recovered = MemoryStore(p)
            self.assertIn("The Bakery [e]", recovered.data["rooms"])

    def test_memory_store_drops_only_malformed_room_keys(self) -> None:
        import json
        with tempfile.TemporaryDirectory() as tmp:
            p = pathlib.Path(tmp) / "mem.json"
            p.write_text(json.dumps({
                "rooms": {
                    "Valid Room [n,s]": {"exits": ["n", "s"], "neighbors": {}, "failed": []},
                    "Legacy Bad Key": {"exits": ["n"], "neighbors": {}, "failed": []},
                }
            }), encoding="utf-8")
            m = MemoryStore(p)
            self.assertIn("Valid Room [n,s]", m.data["rooms"])
            self.assertNotIn("Legacy Bad Key", m.data["rooms"])

    def test_zone_cards_match_room_and_surface_in_map_and_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.current_room = "The Watery Sewer Bend | Dark water [s,w]"
            s.memory.ensure_room(s.current_room, ["s", "w"])
            card = s.memory.find_zone_card(s.current_room)
            self.assertIsNotNone(card)
            self.assertEqual(card["name"], "Midgaard Sewers")

            summary = s.map_summary()
            self.assertIn("Zone: Midgaard Sewers (4-8)", summary)
            prompt = s._build_apfel_prompt("explore sewers", [])
            self.assertIn("ZONE: Midgaard Sewers (4-8) | Hazards:", prompt)

            s.memory.upsert_zone_card("custom_zone", name="Crystal Cavern", levels="6-9", keywords=["crystal"], hazards=["falling rocks"])
            self.assertEqual(s.memory.find_zone_card("Crystal Cavern [n]")["name"], "Crystal Cavern")

    def test_kickoff_populates_stats_and_food_water_keeping_room(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You have 68(80) hit, 100(100) mana and 55(94) movement points.\n"
                "You have 32807 exp, 344 gold coins, and 0 questpoints.\n"
                "This ranks you as Agy the Warrior (level 6).\n"
                "You are standing.",
                "You are carrying:\na canteen\n( 2) a danish pastry\n",
                "You are using:\n<wielded>             a long sword\n",
            ])
            s.last_output = "The Muddy Sewer\n   Mud.\n[ Exits: n e ]\n80H 100M 64V >"
            s._kickoff_state()
            self.assertEqual(s.client.sent, ["score", "inventory", "equipment"])
            self.assertTrue(s.eq_checked)
            self.assertTrue(s.has_wielded_weapon)
            self.assertEqual(s.level, 6)
            self.assertEqual(s.max_hp, 80)
            self.assertEqual(s.max_mv, 94)
            self.assertEqual(s.position, "standing")
            self.assertEqual(s.food_status, "yes")
            self.assertEqual(s.water_status, "yes")
            self.assertIn("The Muddy Sewer", s.last_output)

    def test_parse_room_ignores_none_exit_in_death_trap(self) -> None:
        dt = (
            "Mid-Air\n"
            "   You've just stepped into the most unlucky position in the whole of CircleMUD.\n"
            "[ Exits: None!]\n"
            "0H 100M 48V >"
        )
        room, exits = parse_room(dt)
        self.assertIsNotNone(room)
        self.assertEqual(exits, [])

    def test_tier2_snippets_and_world_digest_export(self) -> None:
        from export_world_digest import render_world_digest

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["Welcome to the Guild of Swordsmen."])
            s.act("read sign")
            snips = s.memory.get_snippets(s.current_room, "", limit=2)
            self.assertEqual(len(snips), 1)
            self.assertIn("Welcome to the Guild of Swordsmen.", snips[0])

            s.memory.record_snippet("cityguard", "Guards assist citizens in Midgaard.")
            s.last_output = "Main St\n   Road.\n[ Exits: e ]\nA cityguard stands here."
            prompt = s._build_apfel_prompt("explore", [])
            self.assertIn("FACTS:", prompt)
            self.assertIn("Guards assist citizens", prompt)

            md = render_world_digest(s.memory)
            self.assertIn("# World Digest", md)
            self.assertIn("## Tier 2 Snippets", md)

    def test_hint_ignores_room_desc_and_strips_articles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            assert s.memory is not None
            s.memory.data["mob_consider"]["snake"] = {"verdict": "maybe", "level": 1}
            s.memory.data["mob_consider"]["cat"] = {"verdict": "maybe", "level": 1}
            s.memory.record_consider("a farmer", "The perfect match!", level=6)
            self.assertIn("farmer", s.memory.data["mob_consider"])
            self.assertNotIn("a farmer", s.memory.data["mob_consider"])

            # Room description mentions coiled snake, cat, and farmer's market — none after [ Exits: ]
            s.last_raw_output = (
                "A Cave Passageway\n"
                "   The cave twists around like a coiled snake near a farmer's market and a cat.\n"
                "[ Exits: e n ]\n"
                "\x1b[33mA bandit springs into action upon seeing you.\x1b[0m\n"
                "80H 100M 48V >"
            )
            s.last_output = (
                "A Cave Passageway\n"
                "   The cave twists around like a coiled snake near a farmer's market and a cat.\n"
                "[ Exits: e n ]\n"
                "A bandit springs into action upon seeing you.\n"
                "80H 100M 48V >"
            )
            self.assertEqual(s._unknown_npc_keyword(), "bandit")
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 48}, []),
                "Unknown NPC -> use 'consider bandit'",
            )

            # Action verb split avoids returning trailing 'knife'
            s.last_raw_output = (
                "A Cavern\n   Papers.\n[ Exits: s ]\n"
                "\x1b[33mA truly immense man laughs at you, and draws his knife!\x1b[0m\n"
                "80H 100M 43V >"
            )
            s.last_output = (
                "A Cavern\n   Papers.\n[ Exits: s ]\n"
                "A truly immense man laughs at you, and draws his knife!\n"
                "80H 100M 43V >"
            )
            self.assertEqual(s._unknown_npc_keyword(), "man")

            # Legacy 'a farmer' key in memory emits 'kill farmer' (never 'kill a farmer')
            s.memory.data["mob_consider"].clear()
            s.memory.data["mob_consider"]["a farmer"] = {"verdict": "The perfect match!", "level": 6, "safe": True, "role": "monster"}
            s.last_raw_output = "A Small Road\n   Road.\n[ Exits: n s ]\n\x1b[33mA farmer walks around.\x1b[0m\n"
            s.last_output = "A Small Road\n   Road.\n[ Exits: n s ]\nA farmer walks around.\n"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 40}, []),
                "Safe XP target -> use 'kill farmer'",
            )

    def test_dark_room_backs_out_after_hold_torch_and_swaps_in_lit_room(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "It is pitch black...",
                "You don't seem to have a torch.",
            ])
            s.act("n")
            self.assertTrue(s.light_out)
            self.assertEqual(s.last_move_dir, "n")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 80, "mv": 80}, []), "Pitch black -> use 'hold torch'")

            # Turn 2: hold torch fails without 'it is pitch black' in output, last_command is now 'hold torch'
            s.act("hold torch")
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 80}, []),
                "Dark & no torch -> back out via 's'",
            )

            # Burned-out torch in a lit room triggers remove torch -> hold torch swap
            s._sync_light_from_text("Your torch flickers and goes out.")
            self.assertTrue(s.need_light_swap)
            s.last_output = "The Temple Square\n   Marble square.\n[ Exits: n s ]\n80H 100M 90V >"
            s.light_out = False
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 80}, []),
                "Light burned out -> use 'remove torch'",
            )
            s.last_command = "remove torch"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 80}, []),
                "Light burned out -> use 'hold torch'",
            )
            s._sync_light_from_text("You light a torch and hold it.")
            self.assertFalse(s.need_light_swap)

    def test_mob_role_matches_full_name_alias_in_consider_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("john the lumberjack", "The perfect match!", level=6)
            s.memory.record_mob_role("lumberjack", "peaceful", "good")
            s.last_output = "A Small Trail Through The Forest\n   Trail.\n[ Exits: s ]\nJohn the Lumberjack is here."
            s._looked_npcs.add("lumberjack")
            self.assertEqual(s.memory.get_mob_role("john the lumberjack"), "peaceful")
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

            s.memory.record_mob_role("john the lumberjack", "peaceful", "good")
            self.assertEqual(s.memory.get_mob_role("lumberjack"), "peaceful")

            s._just_considered_safe = "john the lumberjack"
            s.last_output = "A Small Trail Through The Forest\n   Trail.\n[ Exits: s ]"
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

    def test_flee_guardrail_bypasses_llm_and_high_zone_retreat_hint(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You flee head over heels."])
            s.level = 1
            s.max_hp = 20
            # Critical HP in combat forces 'flee' in autopilot even when hint_only=False without calling apfel
            s.last_output = "The smart newbie hits you.\n6H 100M 80V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", side_effect=AssertionError("LLM must not be called on flee guardrail")):
                res = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("flee", res)
            self.assertEqual(s.client.sent, ["flee"])

            # Entering a zone above level+2 emits a retreat hint via reverse dir or mapped path
            s.level = 1
            s.last_move_dir = "e"
            s.memory.upsert_zone_card("chessboard", name="Chessboard", levels="15-25", keywords=["white square", "chessboard"])
            s.memory.ensure_room("A White Square | Chessboard [e,s,w]", ["e", "s", "w"])
            s.current_room = "A White Square | Chessboard [e,s,w]"
            s.last_output = "A White Square\n   Marble.\n[ Exits: e s w ]\n20H 100M 80V >"
            self.assertEqual(
                s._prioritized_hint(["e", "s", "w"], None, {"hp": 20, "mv": 80}, []),
                "Zone Chessboard (15-25) too high for L1 -> back out via 'w'",
            )

    def test_zone_travel_hint_when_town_mapped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.level = 7
            s.current_room = "The Temple Square [e,n,s,w]"
            s.memory.ensure_room("The Temple Square [e,n,s,w]", ["e", "n", "s", "w"])
            s.memory.ensure_room("The Edge Of The Forest [e,w]", ["e", "w"])
            s.memory.record_move("The Temple Square [e,n,s,w]", "w", "The Edge Of The Forest [e,w]")
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 90, "max_hp": 90}, []),
                "Town mapped, leave to hunt -> use 'goto The Edge Of The Forest'",
            )
            # Suppressed once outside Midgaard
            s.current_room = "The Edge Of The Forest [e,w]"
            self.assertIsNone(s._prioritized_hint([], None, {"hp": 90, "max_hp": 90}, []))

    def test_resolve_room_key_disambiguates_same_base_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = MemoryStore(pathlib.Path(tmp) / "mem.json")
            base = "A Road Through The Plains | You are on a dust covered east-west  [e,w]"
            fp1, fp2, fp3 = "fp-one", "fp-two", "fp-three"
            k1 = m.resolve_room_key(base, fp1, ["e", "w"])
            k2 = m.resolve_room_key(base, fp2, ["e", "w"])
            k3 = m.resolve_room_key(base, fp3, ["e", "w"])
            self.assertEqual(k1, base)
            self.assertNotEqual(k2, base)
            self.assertTrue(k2.startswith(base + " #"))
            self.assertEqual(len({k1, k2, k3}), 3)
            self.assertEqual(m.data["rooms"][k1]["fingerprint"], fp1)
            self.assertEqual(m.data["rooms"][k2]["fingerprint"], fp2)
            # Revisiting any description resolves to the same stable key.
            self.assertEqual(m.resolve_room_key(base, fp1, ["e", "w"]), k1)
            self.assertEqual(m.resolve_room_key(base, fp2, ["e", "w"]), k2)
            self.assertEqual(m.resolve_room_key(base, fp3, ["e", "w"]), k3)
            self.assertEqual(len(m.data["rooms"]), 3)

            # A legacy room entry without a fingerprint adopts the first visit's fingerprint.
            legacy = MemoryStore(pathlib.Path(tmp) / "legacy.json")
            legacy.ensure_room(base, ["e", "w"])
            self.assertEqual(legacy.resolve_room_key(base, fp2, ["e", "w"]), base)
            self.assertEqual(legacy.data["rooms"][base]["fingerprint"], fp2)
            other = legacy.resolve_room_key(base, fp1, ["e", "w"])
            self.assertTrue(other.startswith(base + " #"))
            self.assertEqual(legacy.resolve_room_key(base, fp1, ["e", "w"]), other)

    def test_route_across_colliding_plains_rooms_resolves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            outside_text = (
                "Outside The West Gate Of Midgaard\n"
                "   You are by two small towers that have been built into the city wall and\n"
                "connected with a footbridge across the heavy wooden gate.  To the west you\n"
                "can see the edge of a big forest.\n"
                "[ Exits: e w ]"
            )
            road_texts = [
                (
                    "A Road Through The Plains\n"
                    "   You are on a dust covered east-west road crossing the grassy plains between\n"
                    "Midgaard the forest of Haon-Dor.  An occasional hunter or adventurer can be\n"
                    "seen, heading to or from the forest.  To the east is the walled city, Midgaard,\n"
                    "and to the west the road continues towards a large forest.\n"
                    "[ Exits: e w ]"
                ),
                (
                    "A Road Through The Plains\n"
                    "   You are on a dust covered east-west road through the western plains.  An\n"
                    "occasional hunter or adventurer can be seen, heading to or from the forest.\n"
                    "To the east is the walled city, Midgaard, and to the west the road continues\n"
                    "towards a large forest.\n"
                    "[ Exits: e w ]"
                ),
                (
                    "A Road Through The Plains\n"
                    "   You are on a dust covered east-west road through the western plains.  An\n"
                    "occasional hunter or adventurer can be seen, heading to or from the forest.\n"
                    "To the east is the walled city, Midgaard, and to the west the road ends at\n"
                    "the head of a narrow trail into a large forest.\n"
                    "[ Exits: e w ]"
                ),
            ]
            edge_text = (
                "The Edge Of The Forest\n"
                "   You are standing at the end of a dusty road, near the eastern edge of the\n"
                "large forest of Haon-Dor.  To the east you see the road heading back to the\n"
                "walled city, Midgaard, and to the west is a narrow trail leading through the\n"
                "forest.\n"
                "[ Exits: e w ]"
            )
            s._sync_room_from_text(outside_text)
            outside = s.current_room
            roads = []
            for text in road_texts:
                s._sync_room_from_text(text, move_dir="w")
                roads.append(s.current_room)
            self.assertEqual(len(set(roads)), 3)
            self.assertNotIn(outside, roads)
            s._sync_room_from_text(edge_text, move_dir="w")
            edge = s.current_room
            self.assertNotEqual(edge, roads[-1])

            found = s.memory.find_path(outside, "The Edge Of The Forest")
            self.assertEqual(found, (edge, ["w", "w", "w", "w"]))

            # Reverse walking maps the same distinct room keys and path back east.
            for text in (road_texts[2], road_texts[1], road_texts[0], outside_text):
                s._sync_room_from_text(text, move_dir="e")
            self.assertEqual(s.current_room, outside)
            self.assertEqual(
                s.memory.find_path(edge, "Outside The West Gate Of Midgaard"),
                (outside, ["e", "e", "e", "e"]),
            )

            # Collision-disambiguated keys must survive save/reload (loader filter).
            s.memory.save()
            reloaded = MemoryStore(pathlib.Path(tmp) / "mem.json")
            self.assertEqual(len(reloaded.data["rooms"]), len(s.memory.data["rooms"]))
            self.assertEqual(reloaded.find_path(outside, "The Edge Of The Forest"), (edge, ["w", "w", "w", "w"]))
            self.assertEqual(len({roads[0], roads[1], roads[2]}), 3)
            self.assertIn(roads[1], reloaded.data["rooms"])
            self.assertIn(roads[2], reloaded.data["rooms"])

    def test_duplicate_room_key_records_exit_and_stops_explore_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            forest_text = (
                "A Small Trail Through The Forest\n"
                "   You have just left the shaded path, and you are now standing.\n"
                "[ Exits: n e s w ]\n"
                "86H 100M 50V >"
            )
            s = self._make_session(tmp, [forest_text])
            s._sync_room_from_text(forest_text)
            key = s.current_room
            self.assertEqual(s.memory.unexplored_exits(key), ["n", "e", "s", "w"])
            s.act("n")
            self.assertEqual(s.memory.data["rooms"][key]["neighbors"].get("n"), key)
            self.assertEqual(s.memory.unexplored_exits(key), ["e", "s", "w"])
            self.assertIsNone(s.memory.find_path(key, "nonexistent"))

    def test_get_mob_role_avoids_multiword_last_word_collision(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = MemoryStore(pathlib.Path(tmp) / "mem.json", ttl_hours=0.0)
            # Single-word role still resolves multi-word consider key (lumberjack -> john the lumberjack)
            m.record_mob_role("lumberjack", "peaceful", "good")
            self.assertEqual(m.get_mob_role("john the lumberjack"), "peaceful")
            # Multi-word entries sharing a generic noun (e.g. tbaMUD 'pet shop boy' vs 'tim thief boy')
            # must NOT cross-contaminate each other.
            m.record_mob_role("pet shop boy", "vendor", "good")
            self.assertIsNone(m.get_mob_role("tim thief boy"))
            # Single-word query returns role only when all matching entries agree
            self.assertEqual(m.get_mob_role("boy"), "vendor")
            m.record_mob_role("tim thief boy", "monster", "evil")
            self.assertIsNone(m.get_mob_role("boy"))

    def test_edge_meta_blocks_and_unlocks_bfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem = MemoryStore(pathlib.Path(tmp) / "mem.json")
            mem.ensure_room("Dock [n,e]", ["n", "e"])
            mem.ensure_room("River [w]", ["w"])
            mem.ensure_room("Gate [s]", ["s"])
            mem.record_move("Dock [n,e]", "e", "River [w]")
            mem.record_move("Dock [n,e]", "n", "Gate [s]")

            mem.record_edge_meta("Dock [n,e]", "e", requires="boat")
            self.assertEqual(mem.get_edge_meta("Dock [n,e]", "e").get("requires"), "boat")
            self.assertIsNone(mem.find_path("Dock [n,e]", "River"))
            self.assertEqual(mem.find_path("Dock [n,e]", "River", satisfied_reqs={"boat"}), ("River [w]", ["e"]))

            mem.record_edge_meta("Dock [n,e]", "n", locked=True)
            self.assertIsNone(mem.find_path("Dock [n,e]", "Gate"))
            mem.record_move("Dock [n,e]", "n", "Gate [s]")
            self.assertFalse(mem.get_edge_meta("Dock [n,e]", "n").get("locked", False))
            self.assertEqual(mem.find_path("Dock [n,e]", "Gate"), ("Gate [s]", ["n"]))

    def test_teleporter_pickup_skipped_when_already_carried(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.current_room = "The Reading Room [e]"
            s.last_output = 'A strange device labeled "teleporter" was left here.\n90H 100M 20V >'
            s.has_teleporter = False
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90}, []), "Useful item -> use 'get teleporter'")
            s.has_teleporter = True
            self.assertIsNone(s._prioritized_hint([], None, {"hp": 90}, []))

    def test_structured_contains_tracking_for_room_and_corpse_items(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A small mushroom grows nearby.\n90H 100M 80V >",
                "Forest Path\n   Trees.\n[ Exits: e w ]\nA small mushroom grows nearby.\n90H 100M 80V >",
                "You get a mushroom.\n90H 100M 80V >",
                "A brown fox is dead! R.I.P. You receive 120 experience points.\n90H 100M 80V >",
                "You have 90(90) hit, 100(100) mana and 80(95) movement points.\n90H 100M 80V >",
                "You get 15 coins from the corpse of a brown fox.\n90H 100M 80V >",
                "The corpse of a brown fox seems to be empty.\n90H 100M 80V >",
                "You sacrifice the corpse of a brown fox to the gods.\n90H 100M 80V >",
            ])
            s.act("look")
            s.act("e")
            self.assertEqual(s.room_items, ["A small mushroom grows nearby."])
            s.act("get mushroom")
            self.assertEqual(s.room_items, [])

            s.act("kill fox")
            self.assertEqual(s.unlooted_corpses, 1)
            s.act("score")  # R.I.P. text gone, structured unlooted_corpses still triggers loot hint
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90}, []), "Loot corpse -> use 'get all corpse'")
            s.act("get all corpse")
            self.assertEqual(s.unlooted_corpses, 0)
            self.assertTrue(s.corpse_loot_done)
            self.assertNotEqual(s._prioritized_hint([], None, {"hp": 90}, []), "Loot corpse -> use 'get all corpse'")

            s.act("get all corpse")
            self.assertEqual(s.empty_corpses, 1)
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90}, []), "Clean up empty corpse -> use 'sac corpse'")
            s.act("sac corpse")
            self.assertEqual(s.empty_corpses, 0)
            self.assertTrue(s.corpse_sac_done)
            self.assertNotEqual(
                s._prioritized_hint([], None, {"hp": 90}, []),
                "Clean up empty corpse -> use 'sac corpse'",
            )

    def test_virtual_teleport_edges_in_find_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The Graveyard Entrance\n   Spooky.\n[ Exits: n s ]\n90H 100M 79V >",
                "Crypt\n   Dark.\n[ Exits: s ]\n90H 100M 78V >",
            ])
            s.current_room = "Temple [s]"
            s.memory.ensure_room("Temple [s]", ["s"])
            s.memory.ensure_room("The Graveyard Entrance [n,s]", ["n", "s"])
            s.memory.ensure_room("Crypt [s]", ["s"])
            s.memory.record_move("The Graveyard Entrance [n,s]", "n", "Crypt [s]")
            s.memory.record_teleport("grave", "The Graveyard Entrance [n,s]")

            # Without teleporter: disconnected Graveyard/Crypt are unreachable
            s.has_teleporter = False
            self.assertIsNone(s.memory.find_path("Temple [s]", "Crypt", satisfied_reqs=s._satisfied_edge_reqs()))

            # With teleporter: virtual 'teleport grave' edge bridges to Crypt
            s.has_teleporter = True
            self.assertEqual(
                s.memory.find_path("Temple [s]", "Crypt", satisfied_reqs=s._satisfied_edge_reqs()),
                ("Crypt [s]", ["teleport grave", "n"]),
            )
            ok, text = s._goto_target("Crypt")
            self.assertTrue(ok)
            self.assertEqual(s.client.sent, ["teleport grave", "n"])
            self.assertIn("Arrived at Crypt", text)

    def test_equipment_slots_value_and_scroll_identify(self) -> None:
        from mud_lib.parser import parse_equipment_slots, parse_identify_output, parse_value_output

        slots = parse_equipment_slots([
            "<used as light>      a torch (lit)",
            "<worn on head>       a leather cap",
            "<wielded>            a sharp dagger..it glows",
        ])
        self.assertEqual(slots["used as light"]["kw"], "torch")
        self.assertEqual(slots["worn on head"]["kw"], "cap")
        self.assertEqual(slots["wielded"]["kw"], "dagger")

        self.assertEqual(parse_value_output("The armorer tells you, 'I'll give you 18 gold coins for that!'"), 18)
        self.assertIsNone(parse_value_output("The armorer says, 'I don't buy that.'"))

        scroll_info = parse_identify_output(
            "Object 'helm iron', Item type: ARMOR\n"
            "Type: ARMOR\n"
            "Can be worn on: TAKE HEAD\n"
            "Weight: 4, Value: 150, Cost/day: 0\n"
            "AC-apply: [4]\n"
        )
        self.assertEqual(scroll_info["type"], "ARMOR")
        self.assertEqual(scroll_info["ac_apply"], 4)
        self.assertIn("HEAD", scroll_info["wear"])

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are using:\n<worn on head>       a leather cap\n<wielded>            a dagger\n90H 100M 90V >",
                "The armorer tells you, 'I'll give you 12 gold coins for that!'\n90H 100M 90V >",
                "You recite a scroll of identify which dissolves.\n"
                "Object 'iron helm'\nType: ARMOR\nCan be worn on: TAKE HEAD\nAC-apply: [4]\n90H 100M 90V >",
                "You stop using a leather cap.\n90H 100M 90V >",
            ])
            s.act("eq")
            self.assertEqual(s.eq_slots["worn on head"]["kw"], "cap")
            self.assertEqual(s.eq_slots["wielded"]["kw"], "dagger")
            s.act("value cap")
            self.assertEqual(s.item_values["cap"], 12)
            s.act("recite scroll helm")
            self.assertEqual(s.identified_items["helm"]["ac_apply"], 4)
            s.act("remove cap")
            self.assertNotIn("worn on head", s.eq_slots)

    def test_is_in_combat_clears_on_two_space_rip(self) -> None:
        from mud_lib.parser import is_in_combat

        rip_text = (
            "You slash the sewer rat hard.\n"
            "The sewer rat is dead!  R.I.P.\n"
            "You receive 836 experience points.\n"
        )
        self.assertFalse(is_in_combat(rip_text))

    def test_auto_learn_one_way_drop_and_poison_hazard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The Quadruple Junction Under The Dump\n   Pipes lead everywhere.\n[ Exits: n e s w u ]\n90H 100M 90V >",
                "The Odd Room With Smooth Walls\n   You fall and fall and fall...\n[ Exits: d ]\n90H 100M 85V >",
                "the snake bites you!\nYou feel very sick.\n85H 100M 85V >",
            ])
            s.memory.upsert_zone_card("sewers", name="Midgaard Sewers", levels="4-8", keywords=["odd room", "quadruple junction"])
            s.act("look")
            src_room = s.current_room
            s.act("w")
            dst_room = s.current_room
            self.assertTrue(s.memory.get_edge_meta(src_room, "w").get("one_way"))
            self.assertTrue(any("one-way drop" in sn for sn in s.memory.data["snippets"].get(dst_room, [])))

            s.act("wait")
            self.assertTrue(any("poison hazard: snake" in sn for sn in s.memory.data["snippets"].get(dst_room, [])))
            self.assertIn("snake can poison", s.memory.data["zone_cards"]["sewers"]["hazards"])

    def test_eat_preserves_bag_items_and_city_gate_omits_key_requirement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Inside The West Gate Of Midgaard\n   Towers.\n[ Exits: e s w ]\n90H 100M 90V >",
                "You are carrying:\na danish pastry\n( 5) a dagger\n90H 100M 90V >",
                "You eat a danish pastry.\n90H 100M 90V >",
                "It seems to be locked.\n90H 100M 90V >",
            ])
            s.act("look")
            s.act("inventory")
            s.act("eat danish")
            self.assertEqual(s.bag_items, ["a dagger"])

            s.act("w")
            meta = s.memory.get_edge_meta(s.current_room, "w")
            self.assertTrue(meta.get("locked"))
            self.assertIsNone(meta.get("requires"))


if __name__ == "__main__":
    unittest.main()
