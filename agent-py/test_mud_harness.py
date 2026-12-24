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


class TestMudAgent(unittest.TestCase):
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


class TestMudMcp(unittest.TestCase):
    def _make_session(self, tmp: str, responses: list[str] | None = None) -> MudSession:
        s = MudSession(runs_dir=pathlib.Path(tmp) / "runs")
        s.memory = MemoryStore(pathlib.Path(tmp) / "mem.json")
        s.client = FakeClient(responses)
        s.current_room = "A Nexus [e,n,s,w]"
        s.memory.ensure_room(s.current_room, ["n", "e", "s", "w"])
        return s

    def test_xp_regex_handles_numeric_and_one_lousy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The creepy crawler is dead!  R.I.P.\nYou receive one lousy experience point.",
                "The newbie monster is dead!  R.I.P.\nYou receive 134 experience points.",
            ])
            s.act("wait")
            self.assertEqual(s.memory.data["mob_xp"]["creepy crawler"], 1)
            self.assertIn("creepy crawler", s.memory.zero_xp_mobs())

            s.act("wait")
            self.assertEqual(s.memory.data["mob_xp"]["newbie monster"], 134)
            self.assertNotIn("newbie monster", s.memory.zero_xp_mobs())

    def test_prioritized_hint_respects_canonical_skip_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("crawler", "The perfect match!", level=1)
            s.memory.record_mob_role("crawler", "monster", "neutral")
            s.last_output = "A creepy crawler is scuttling along the floor."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Safe XP target -> use 'kill crawler'")
            s.memory.record_mob_xp("creepy crawler", 1)
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

    def test_consider_rating_rechecks_after_level_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You would need some luck!"])
            s.level = 1
            s.act("consider quasit")
            self.assertFalse(s.memory.is_mob_safe("quasit", level=1))
            self.assertIsNone(s.memory.is_mob_safe("quasit", level=2))
            s.level = 2
            s.last_output = "A funny little imp-like thing (a quasit perhaps?) is sneaking about here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Re-check target -> use 'consider quasit'")

    def test_goto_unknown_room_does_not_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            out = s.goto("nonexistent room")
            self.assertIn("No mapped path found", out)
            self.assertEqual(s.client.sent, [])

    def test_recover_only_triggers_bakery_on_exact_missing_food(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You are carrying:\na danish pastry\n", "What a delicious danish! You eat a danish pastry."])
            s.hungry = True
            s.recover()
            self.assertEqual(s.client.sent, ["inventory", "eat danish"])
            self.assertFalse(s.hungry)

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You are carrying:\na potato\n", "You eat a potato."])
            s.hungry = True
            s.recover()
            self.assertEqual(s.client.sent, ["inventory", "eat potato"])
            self.assertFalse(s.hungry)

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

    def test_low_hp_or_stamina_recovery_and_stand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You go to sleep.",
                "40H 100M 75V >",
            ])
            s.last_output = "10H 100M 12V >"
            self.assertEqual(s._prioritized_hint([], None, parse_score_stats(s.last_output), []), "Low HP -> use 'recover'")
            s.last_output = "90H 100M 18V >"
            self.assertFalse(s._needs_rest())
            s.last_output = "90H 100M 4V >"
            self.assertEqual(s._prioritized_hint([], None, parse_score_stats(s.last_output), []), "Low stamina -> use 'recover'")
            s.recover()
            self.assertEqual(s.client.sent, ["sleep"])
            self.assertEqual(s.position, "sleeping")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 10, "mv": 12}, []), "Resting -> use 'wait'")
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Check recovery -> use 'score'")

            s.recover()
            self.assertEqual(s.client.sent, ["sleep"])
            self.assertEqual(s._prioritized_hint([], None, {"hp": 45, "mv": 80}, []), "Recovered -> use 'wake'")

            s._sync_position_from_text("You awaken, and sit up.")
            self.assertEqual(s.position, "resting")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 45, "mv": 80}, []), "Recovered -> use 'stand'")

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

    def test_light_out_hint_and_recover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["It is pitch black...", "You hold a torch."])
            s.act("n")
            self.assertTrue(s.light_out)
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Pitch black -> use 'hold torch'")
            s.recover()
            self.assertEqual(s.client.sent, ["n", "hold torch"])
            self.assertFalse(s.light_out)

    def test_mob_yield_and_gold_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The quasit is dead!  R.I.P.\nYou receive 337 experience points.",
                "You get a little pile of gold coins from the corpse of the quasit.\nThere were 30 coins.",
            ])
            s.act("wait")
            s.act("get all corpse")
            self.assertIn("Top Yield Mobs: quasit (~337xp/30g)", s.map_summary())

    def test_unknown_npc_suggests_consider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["Easy."])
            s.last_output = (
                "The Beginning Of The Passage\n   A long corridor.\n[ Exits: e s ]\n"
                "A creepy little crawling thing is scuttling along the floor at your feet."
            )
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Unknown NPC -> use 'consider thing'")
            s.act("consider thing")
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Inspect NPC -> use 'look thing'")
            s._looked_npcs.add("thing")
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Safe XP target -> use 'kill thing'")

    def test_failed_exits_excluded_from_unexplored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_failure(s.current_room, "e")
            self.assertNotIn("e", s.memory.unexplored_exits(s.current_room))
            self.assertNotIn("Unexplored: n,e", s._format_turn_result("ok"))
            prompt = s._build_apfel_prompt("explore", [])
            state_line = next(l for l in prompt.splitlines() if l.startswith("STATE:"))
            self.assertIn("Unexplored=n,s,w", state_line)
            self.assertNotIn("Explore exit -> use 'e'", prompt)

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

    def test_llm_bare_eat_and_search_blocked(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        from mud_lib.policy import guard_invalid_command
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "North Room\n   Desc.\n[ Exits: s ]\n100H 100M 90V >",
            ])
            self.assertEqual(guard_invalid_command(s, "eat", "recover"), "recover")
            self.assertIsNone(guard_invalid_command(s, "eat danish", "recover"))
            self.assertEqual(guard_invalid_command(s, "search", None), "look")
            self.assertEqual(guard_invalid_command(s, "search water", "w"), "w")
            self.assertEqual(guard_invalid_command(s, "attack squirrel", "consider squirrel"), "consider squirrel")
            s.current_room = "The Dark Alley | The alley continues east. [e,s,w]"
            self.assertEqual(guard_invalid_command(s, "kill mercenary", "w"), "w")
            self.assertEqual(guard_invalid_command(s, "kill mercenary", None), "look")
            s.current_room = "A Trail In The Forest | Trees. [e,w]"
            self.assertIsNone(guard_invalid_command(s, "kill mercenary", "w"))
            s.current_room = "A Nexus [e,n,s,w]"
            self.assertEqual(guard_invalid_command(s, "drink", None), "look")
            s.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("find water", "search", "")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertEqual(s.client.sent, ["n"])
            self.assertIn("blocked invalid cmd: search", out)

    def test_invalid_move_guard_and_known_exit_fallback(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        from mud_lib.policy import guard_invalid_move
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The Entrance Hall Of The Grunting Boar Inn\n   Hall.\n[ Exits: e w ]\n90H 100M 78V >",
            ])
            boar = "The Grunting Boar | You are standing in the bar. [w]"
            hall = "The Entrance Hall Of The Grunting Boar Inn | Hall. [e,w]"
            s.memory.ensure_room(hall, ["e", "w"])
            s.memory.ensure_room(boar, ["w"])
            s.current_room = boar
            s.memory.record_move(boar, "w", hall)
            s.memory.record_move(hall, "e", boar)
            s.memory.record_move(hall, "w", hall)
            self.assertEqual(guard_invalid_move(s, "e", None), "w")
            self.assertEqual(guard_invalid_move(s, "e", "w"), "w")
            self.assertIsNone(guard_invalid_move(s, "w", None))
            self.assertIsNone(guard_invalid_move(s, "west", None))
            self.assertIsNone(guard_invalid_move(s, "look", None))

            s.last_output = "Alas, you cannot go that way...\n90H 100M 79V >"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 90, "mv": 79}, ["e", "s"]),
                "Leave room -> use 'w'",
            )

            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("try east", "e", "")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertEqual(s.client.sent, ["w"])
            self.assertIn("blocked invalid move: e", out)

            s2 = self._make_session(tmp, [
                "The Grunting Boar\n   You are standing in the bar.\n[ Exits: w ]\n90H 100M 78V >",
                "Alas, you cannot go that way...\n90H 100M 77V >",
            ])
            s2.act("w")
            self.assertIn("The Grunting Boar", s2.last_room_output)
            s2.act("e")
            self.assertEqual(s2.last_output.splitlines()[0], "Alas, you cannot go that way...")
            self.assertIn("The Grunting Boar", s2.last_room_output)
            prompt = s2._build_apfel_prompt("explore", [])
            self.assertIn("ROOM_CONTEXT (unchanged):", prompt)
            self.assertIn("[ Exits: w ]", prompt)

    def test_natural_talk_command_translates_to_look(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        from mud_lib.policy import translate_llm_command
        self.assertEqual(translate_llm_command("talk head postmaster"), "look head postmaster")
        self.assertEqual(translate_llm_command("talk to baker"), "look baker")
        self.assertEqual(translate_llm_command("TALK WITH Bob"), "look bob")
        self.assertEqual(translate_llm_command("talk"), "look")
        self.assertIsNone(translate_llm_command("look head postmaster"))
        self.assertIsNone(translate_llm_command("say hello"))

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You see the head postmaster sorting letters.\n90H 100M 90V >",
            ])
            s.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("check vendor", "talk head postmaster", "")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertEqual(s.client.sent, ["look head postmaster"])
            self.assertIn("translated natural cmd: talk head postmaster", out)

    def test_prompt_overrides_stale_or_empty_default_personality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            empty_prompt = s._build_apfel_prompt("solve thirst > hunger and explore", [])
            self.assertIn("PERSONALITY: Needs=none (do NOT drink/eat/recover). Focus on GOAL.", empty_prompt)
            self.assertNotIn("Prioritize", empty_prompt)
            self.assertIn("GOAL: and explore", empty_prompt)

            s.personality = "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse')."
            stale_prompt = s._build_apfel_prompt("explore", [])
            self.assertIn("PERSONALITY: Needs=none (do NOT drink/eat/recover). Focus on GOAL.", stale_prompt)
            self.assertNotIn("Prioritize", stale_prompt)

            s.personality = ""
            custom_prompt = s._build_apfel_prompt("explore", [], personality="collect coins")
            self.assertIn("PERSONALITY: collect coins | Needs=none (do NOT drink/eat/recover). Focus on GOAL.", custom_prompt)

            s.personality = "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse')."
            s.thirsty = True
            thirsty_prompt = s._build_apfel_prompt("explore", [])
            self.assertIn("Follow HINT; otherwise explore safe rooms", thirsty_prompt)
            self.assertNotIn("Prioritize", thirsty_prompt)

    def test_unneeded_consumption_guard_blocks_commands(self) -> None:
        from mud_lib.policy import guard_unneeded_consumption
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            self.assertEqual(guard_unneeded_consumption(s, "drink water", "w"), "w")
            self.assertEqual(guard_unneeded_consumption(s, "eat danish", None), "look")
            self.assertEqual(guard_unneeded_consumption(s, "fill canteen", "w"), "w")
            self.assertEqual(guard_unneeded_consumption(s, "taste bread", None), "look")
            self.assertIsNone(guard_unneeded_consumption(s, "recover", "w"))
            s.thirsty = True
            self.assertIsNone(guard_unneeded_consumption(s, "drink water", "w"))
            self.assertIsNone(guard_unneeded_consumption(s, "fill canteen", "w"))
            self.assertEqual(guard_unneeded_consumption(s, "eat danish", "w"), "w")
            s.thirsty = False
            s.hungry = True
            self.assertIsNone(guard_unneeded_consumption(s, "eat danish", "w"))
            self.assertEqual(guard_unneeded_consumption(s, "drink water", "w"), "w")

    def test_autopilot_blocks_unneeded_consumption(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >",
            ])
            s.last_output = "A Nexus\n[ Exits: n e s w ]\n100H 100M 90V >"
            with mock.patch.object(llm_mod, "find_apfel_bin", return_value="/bin/true"), \
                 mock.patch.object(llm_mod, "ask_apfel_cli", return_value=("find water", "drink water", "")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertEqual(s.client.sent, ["n"])
            self.assertIn("blocked unneeded consumption: drink water", out)

    def test_autopilot_closed_door_guardrail_forces_open_hint(self) -> None:
        from unittest import mock
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Okay.\nNorth Room\n   Desc.\n[ Exits: s ]\n100H 100M 90V >",
            ])
            s.last_command = "n"
            s.last_output = "The gate seems to be closed.\n100H 100M 90V >"
            with mock.patch("mud_lib.llm.ask_apfel_cli", side_effect=AssertionError("LLM should not be called on open-door guardrail")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertEqual(s.client.sent, ["open gate n"])
            self.assertIn("guardrail:", out)
            # A failed open attempt is not suggested again (prevents open-loop)
            s.last_output = "The gate seems to be closed.\n100H 100M 90V >"
            hint = s._prioritized_hint([], None, {"hp": 100, "mv": 90}, ["open gate n"])
            self.assertNotIn("open gate n", hint or "")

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

    def test_hunger_remains_when_eat_followed_by_hungry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s._sync_needs_from_text("You eat a crumb.\nYou are hungry.")
            self.assertTrue(s.hungry)

    def test_corpse_line_does_not_trigger_kill_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("newbie monster", "The perfect match!", level=1)
            s.last_output = "A Nexus\n   Intersection.\n[ Exits: n e s w ]\nThe corpse of the newbie monster is lying here."
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

            s.memory.record_consider("thing", "The perfect match!", level=1)
            s.last_output = "The Dark Passageway\n   You can't see anything but the ground.\n[ Exits: n s ]"
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

    def test_find_path_prefers_exact_title_over_substring(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.ensure_room("The Temple Square | Square [n,s]", ["n", "s"])
            s.memory.ensure_room("The Temple Of Midgaard | Temple [d,n]", ["d", "n"])
            s.memory.record_move("The Temple Square | Square [n,s]", "n", "The Temple Of Midgaard | Temple [d,n]")
            found = s.memory.find_path("The Temple Square | Square [n,s]", "The Temple Of Midgaard")
            self.assertEqual(found, ("The Temple Of Midgaard | Temple [d,n]", ["n"]))

    def test_goto_stops_on_unopenable_closed_door(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The door seems to be closed.",
                "It seems to be locked.",
            ])
            s.memory.ensure_room("Target Room [w]", ["w"])
            s.memory.record_move(s.current_room, "e", "Target Room [w]")
            out = s.goto("Target Room")
            self.assertIn("Stopped goto", out)
            self.assertIn("e", s.memory.data["rooms"][s.current_room]["failed"])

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

    def test_goto_locked_gate_records_blocked_edge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The gate seems to be closed.\n90H 100M 10V >",
                "It is locked, and you do not have the key!\n90H 100M 10V >",
            ])
            outside = "Outside The West Gate Of Midgaard [e,w]"
            inside = "Inside The West Gate Of Midgaard [e,s,w]"
            s.current_room = outside
            s.memory.ensure_room(outside, ["e", "w"])
            s.memory.ensure_room(inside, ["e", "w"])
            s.memory.record_move(outside, "e", inside)
            out = s.goto("Inside The West Gate")
            self.assertIn("Stopped goto", out)
            self.assertEqual(s.client.sent, ["e", "open gate e"])
            entry = s.memory.data["rooms"][outside]
            self.assertIn("e", entry["failed"])
            # The mapped neighbor stays known, but the active lock blocks BFS.
            self.assertEqual(entry["neighbors"]["e"], inside)
            # Subsequent goto does not plan through the blocked edge
            s.client.sent.clear()
            out2 = s.goto("Inside The West Gate")
            self.assertIn("No mapped path found", out2)
            self.assertEqual(s.client.sent, [])

            # After the lock TTL expires, the edge reopens without manual cleanup.
            entry["edge_meta"]["e"]["last_verified"] = 1.0
            self.assertEqual(s.memory.find_path(outside, "Inside The West Gate"), (inside, ["e"]))
            self.assertNotIn("e", s.memory.effective_failed_commands(outside))

    def test_goto_closed_gate_records_blocked_edge_without_retrying_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["The gate seems to be closed.\n90H 100M 10V >"])
            outside = "Outside The West Gate Of Midgaard [e,w]"
            inside = "Inside The West Gate Of Midgaard [e,s,w]"
            s.current_room = outside
            s.memory.ensure_room(outside, ["e", "w"])
            s.memory.ensure_room(inside, ["e", "w"])
            s.memory.record_move(outside, "e", inside)
            s.memory.record_failure(outside, "open gate e")
            out = s.goto("Inside The West Gate")
            self.assertIn("closed door", out)
            self.assertEqual(s.client.sent, ["e"])
            entry = s.memory.data["rooms"][outside]
            self.assertIn("e", entry["failed"])
            self.assertEqual(entry["neighbors"]["e"], inside)

    def test_light_out_does_not_clear_on_unrelated_hold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You hold a sword."])
            s.light_out = True
            s.act("look")
            self.assertTrue(s.light_out)

    def test_needs_rest_uses_cached_max_hp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You have 50(57) hit, 100(100) mana and 80(88) movement points.",
                "20H 100M 80V >",
            ])
            s.act("score")
            self.assertEqual(s.max_hp, 57)
            s.act("look")
            self.assertTrue(s._needs_rest())

    def test_unknown_npc_skips_floor_items_and_kill_keeps_unsafe_consider(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You would need a lot of luck!",
                "The dragon is dead!  R.I.P.\nYou receive 500 experience points.",
            ])
            s.last_output = "Room\n   Desc.\n[ Exits: n ]\nA small dagger is lying here."
            self.assertIsNone(s._unknown_npc_keyword())
            s.last_output = "Field\n   Desc.\n[ Exits: n ]\nA small pile of cracked corn is here.\nA large boulder is here."
            self.assertIsNone(s._unknown_npc_keyword())
            s.last_output = "Field\n   Desc.\n[ Exits: n ]\nA small pile of cracked corn is here.\nA fluffy bunny is here."
            self.assertEqual(s._unknown_npc_keyword(), "bunny")
            s.act("consider dragon")
            s.act("wait")
            self.assertFalse(s.memory.is_mob_safe("dragon", level=1))

    def test_live_log_rotates_with_backup_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            s = MudSession(runs_dir=runs, max_log_bytes=40, log_backups=2, code_version="test")
            for i in range(6):
                s.log_live(f"entry-{i:02d} " + ("x" * 35))
            self.assertTrue(s.live_log.exists())
            self.assertTrue((runs / "live.log.1").exists())
            self.assertTrue((runs / "live.log.2").exists())
            self.assertFalse((runs / "live.log.3").exists())
            self.assertIn("entry-05", s.live_log.read_text(encoding="utf-8"))
            self.assertIn("entry-04", (runs / "live.log.1").read_text(encoding="utf-8"))
            self.assertIn("entry-03", (runs / "live.log.2").read_text(encoding="utf-8"))

    def test_live_log_zero_backups_truncates_without_backup_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            s = MudSession(runs_dir=runs, max_log_bytes=20, log_backups=0, code_version="test")
            s.log_live("first entry that exceeds limit")
            s.log_live("second entry")
            self.assertFalse((runs / "live.log.1").exists())
            content = s.live_log.read_text(encoding="utf-8")
            self.assertNotIn("first entry", content)
            self.assertIn("second entry", content)

    def test_live_log_rotates_on_version_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            s1 = MudSession(runs_dir=runs, max_log_bytes=1024 * 1024, log_backups=3, code_version="v1")
            s1.log_live("run one")
            s1.log_live("run one again")
            self.assertFalse((runs / "live.log.1").exists())

            s2 = MudSession(runs_dir=runs, max_log_bytes=1024 * 1024, log_backups=3, code_version="v2")
            s2.log_live("run two")
            self.assertTrue((runs / "live.log.1").exists())
            self.assertIn("# version: v1", (runs / "live.log.1").read_text(encoding="utf-8"))
            current = s2.live_log.read_text(encoding="utf-8")
            self.assertTrue(current.startswith("# version: v2\n"))
            self.assertIn("run two", current)
            self.assertNotIn("run one", current)

    def test_apfel_prompt_includes_exits_food_and_suppresses_recover_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You don't seem to have a danish."])
            s.memory.ensure_room("Lobby [e,w]", ["e", "w"])
            s.memory.record_move(s.current_room, "e", "Lobby [e,w]")
            prompt_ok = s._build_apfel_prompt("explore Midgaard", [])
            self.assertIn("EXITS: n->?, e->Lobby [e,w], s->?, w->?", prompt_ok)
            self.assertIn("Food=unknown", prompt_ok)
            self.assertIn("do NOT drink/eat/recover", prompt_ok)

            s.hungry = True
            s.recover()
            self.assertEqual(s.food_status, "none")
            self.assertIsNone(s._recovery_hint())
            prompt_blocked = s._build_apfel_prompt("explore Midgaard", [])
            self.assertIn("Food=none", prompt_blocked)
            self.assertIn("NEEDS_NOTE:", prompt_blocked)
            self.assertIn("HINT: Explore exit -> use 'n'", prompt_blocked)

            s.memory.ensure_room("New Street [n,s]", ["n", "s"])
            self.assertIsNone(s._recovery_hint())

            s.memory.ensure_room("The Bakery [e]", ["e"])
            # Unreachable/unconnected rooms should not trigger a useless recover loop
            self.assertIsNone(s._recovery_hint())
            s.memory.record_move(s.current_room, "s", "The Bakery [e]")
            self.assertEqual(s._recovery_hint(), "Solve hunger -> use 'recover'")

    def test_apfel_prompt_sanitizes_graphic_flavor_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.last_output = (
                "Corn Field\nMost of the straw has been picked away from its fragile little body.\n"
                "A mouse is incapacitated and will slowly die, if not aided.\n"
                "You pierce a mouse's heart, you heartbreaker you...\n"
                "A crow is dead! R.I.P. Your blood freezes as you hear a crow's death cry.\n"
                "The corpse of a mouse is lying here."
            )
            prompt = s._build_apfel_prompt("explore newbie zone", ["kill crow -> A crow is dead! R.I.P."])
            for banned in ("fragile little body", "blood", "death cry", "R.I.P.", "will slowly die", "incapacitated", "mouse's heart", "corpse of"):
                self.assertNotIn(banned, prompt)
            self.assertIn("fallen figure", prompt)
            self.assertIn("defeat cue", prompt)
            self.assertIn("marks", prompt)
            self.assertIn("the remains of a mouse", prompt)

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

    def test_recover_skips_buy_and_drink_when_goto_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["It is empty.", "You are carrying:\nNothing.\n", "You don't seem to have a danish."])
            s.thirsty = True
            s.hungry = True
            out = s.recover()
            self.assertIn("Recovery skipped", out)
            self.assertEqual(s.client.sent, ["drink canteen", "inventory", "eat danish"])
            self.assertEqual(s.water_status, "none")
            self.assertNotIn("drink fountain", s.client.sent)
            self.assertNotIn("buy 2 danish", s.client.sent)

    def test_recover_drinks_canteen_before_temple_and_refills_at_fountain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You drink the water.\nYou don't feel thirsty any more."])
            s.thirsty = True
            out = s.recover()
            self.assertIn("drink canteen", out)
            self.assertEqual(s.client.sent, ["drink canteen"])
            self.assertFalse(s.thirsty)

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "It is empty.",
                "You drink the clear water.\nYou don't feel thirsty any more.",
                "You gently fill a canteen from the large fountain.",
            ])
            s.current_room = "The Temple Square [e,n,s,w]"
            s.memory.ensure_room(s.current_room, ["e", "n", "s", "w"])
            s.thirsty = True
            out = s.recover()
            self.assertIn("drink fountain + fill canteen", out)
            self.assertEqual(s.client.sent, ["drink canteen", "drink fountain", "fill canteen fountain"])
            self.assertEqual(s.water_status, "yes")

    def test_telnet_eof_raises_connection_error_and_session_clears_client(self) -> None:
        class FakeSock:
            def __init__(self, payloads: list[bytes]):
                self._payloads = list(payloads)
                self.closed = False

            def recv(self, _n: int) -> bytes:
                if self._payloads:
                    return self._payloads.pop(0)
                return b""

            def sendall(self, _data: bytes) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        client = TelnetClient.__new__(TelnetClient)
        client.sock = FakeSock([b""])
        client.closed = False
        client.iac_state = {"in_sb": False, "sb_iac": False, "pending_iac": False, "iac_skip": 0}
        with self.assertRaises(ConnectionError):
            client.read_turn(debounce=0.01, max_wait=0.2)
        self.assertTrue(client.closed)

        client2 = TelnetClient.__new__(TelnetClient)
        client2.sock = FakeSock([b"Goodbye!\r\n", b""])
        client2.closed = False
        client2.iac_state = {"in_sb": False, "sb_iac": False, "pending_iac": False, "iac_skip": 0}
        self.assertEqual(client2.read_turn(debounce=0.01, max_wait=0.2).strip(), "Goodbye!")
        self.assertTrue(client2.closed)

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)

            class EofClient(FakeClient):
                def read_turn(self, debounce: float = 0.45, max_wait: float = 4.0) -> str:
                    raise ConnectionError("Telnet peer closed the connection (EOF).")

                def close(self) -> None:
                    pass

            s.client = EofClient()
            with self.assertRaises(RuntimeError) as ctx:
                s.act("look")
            self.assertIn("Connection lost", str(ctx.exception))
            self.assertIsNone(s.client)

    def test_autopilot_hint_only_logs_hint_and_adherence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "North Room\n   Desc.\n[ Exits: s ]\n50H 100M 88V >",
            ])
            out = s.autopilot("explore", turns=1, hint_only=True)
            self.assertIn("HINT adherence: 1/1 (100%)", out)
            self.assertEqual(s.client.sent, ["n"])
            log_text = s.live_log.read_text(encoding="utf-8")
            self.assertIn("hint=\"Explore exit -> use 'n'\"", log_text)
            self.assertIn("HINT adherence: 1/1 (100%)", log_text)

    def test_initialize_negotiates_protocol_version_and_sanitize_optional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            resp = handle_request(s, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}})
            self.assertEqual(resp["result"]["protocolVersion"], SUPPORTED_PROTOCOL_VERSION)
            s.last_output = "The corpse of a mouse is lying here."
            self.assertIn("corpse of", s._build_apfel_prompt("explore", [], sanitize=False))
            self.assertNotIn("corpse of", s._build_apfel_prompt("explore", [], sanitize=True))

    def test_boat_failure_marker_and_combat_round_markers(self) -> None:
        self.assertTrue(is_in_combat("A farmer stabs at you, missing by a good mile or so!"))
        self.assertTrue(is_in_combat("Your desperate slash at a weasel is easily avoided by her."))
        self.assertTrue(is_in_combat("A farmer is incapacitated and will slowly die, if not aided."))
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["You need a boat to go there."])
            s.act("s")
            self.assertIn("s", s.memory.data["rooms"][s.current_room]["failed"])

    def test_awaken_position_sync_and_closed_gate_auto_open(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["Okay.", "High Tower\n   Desc.\n[ Exits: s ]\n60H 100M 50V >"])
            s.position = "sleeping"
            s._sync_position_from_text("You awaken, and sit up.")
            self.assertEqual(s.position, "resting")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 50, "mv": 80}, []), "Recovered -> use 'stand'")
            s.position = "sleeping"
            s._sync_position_from_text("You are already awake...")
            self.assertEqual(s.position, "resting")

            s.position = "standing"
            s.last_command = "n"
            s.last_output = "The gate seems to be closed."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Door closed -> use 'open gate n'")
            s.auto_open_door_if_closed("n")
            self.assertEqual(s.client.sent, ["open gate n", "n"])

    def test_last_error_in_prompt_and_autopilot_stats_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "North Room\n   Desc.\n[ Exits: s ]\n"
                "A rat is dead!  R.I.P.\n"
                "You receive 42 experience points.\n"
                "There were 15 coins.\n"
                "60H 100M 88V >",
            ])
            s.last_output = "You need a boat to go there.\n65H 100M 88V >"
            prompt = s._build_apfel_prompt("explore", [])
            self.assertIn("LAST_ERROR: You need a boat to go there.", prompt)

            out = s.autopilot("explore", turns=1, hint_only=True)
            self.assertIn("Stats: HP 65->60 | XP +42 | Gold +15 | Kills: 1 | New rooms: +1", out)
            import json
            rows = [json.loads(line) for line in s.gameplay_log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["cmd"], "n")
            self.assertEqual(rows[0]["hp"], 60)
            self.assertEqual(rows[0]["mv"], 88)
            self.assertIn("A rat is dead!", rows[0]["output"])

    def test_guard_presence_blocks_kill_and_triggers_flee_in_combat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("beggar", "The perfect match!", level=5)
            s.last_output = (
                "Poor Alley\n   You are on Poor Alley.\n[ Exits: e w ]\n"
                "A cityguard stands here.\nA beggar is here, asking for a few coins."
            )
            hint = s._prioritized_hint(["e"], None, {"hp": 52, "mv": 39}, [])
            self.assertEqual(hint, "Explore exit -> use 'e'")

            s.last_output = "The cityguard slashes you.\n37H 100M 39V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 37, "mv": 39}, []), "Guard aggro! Use 'flee'")

            s.last_output = "The Black King massacres you to small fragments with its hit.\nThat really did HURT!\n37H 100M 85V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 37, "mv": 85}, []), "Severe damage! Use 'flee'")

    def test_protected_npcs_and_empty_corpse_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("weaponsmith", "Easy.", level=6)
            s.last_output = "The Weapon Shop\n   Metal.\n[ Exits: s ]\nA weaponsmith is standing here."
            self.assertEqual(s._prioritized_hint(["s"], None, {"hp": 68, "mv": 80}, []), "Explore exit -> use 's'")

            # Mercenary in the thieves' alley (Midgaard) is friendly, even if rated Easy/monster
            s.memory.record_consider("mercenary", "Easy.", level=7)
            s.memory.record_mob_role("mercenary", "monster", "neutral")
            s.current_room = "The Dark Alley | The alley continues east. [e,s,w]"
            s.last_output = (
                "The Dark Alley\n   The alley continues east.\n[ Exits: e s w ]\n"
                "A mercenary is waiting for a job here."
            )
            self.assertEqual(s._prioritized_hint(["e"], None, {"hp": 89, "mv": 42}, []), "Explore exit -> use 'e'")

            # Mercenary outside Midgaard can still be fought when consider rates it safe
            s.current_room = "A Trail In The Forest | Trees. [e,w]"
            s._looked_npcs.add("mercenary")
            s.last_output = (
                "A Trail In The Forest\n   Trees.\n[ Exits: e w ]\n"
                "A mercenary is waiting for a job here."
            )
            self.assertEqual(s._prioritized_hint(["e"], None, {"hp": 89, "mv": 42}, []), "Safe XP target -> use 'kill mercenary'")

            s.last_output = "The corpse of the sewer rat seems to be empty.\n68H 100M 55V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 68, "mv": 55}, []), "Clean up empty corpse -> use 'sac corpse'")

    def test_inventory_vendor_and_level_up_practice_rules(self) -> None:
        from mud_lib.parser import parse_inventory_items
        from mud_lib.policy import can_afford_purchase, is_protected_item

        inv_text = (
            "You are carrying:\n"
            "( 2) the teleporter\n"
            "a canteen\n"
            "( 4) a shiny newbie dagger ..It has a soft glowing aura!\n"
            "a pitchfork\n"
            "68H 100M 80V >"
        )
        items = parse_inventory_items(inv_text)
        self.assertEqual(items, ["the teleporter", "a canteen", "a shiny newbie dagger", "a pitchfork"])
        self.assertTrue(is_protected_item("the teleporter"))
        self.assertTrue(is_protected_item("a canteen"))
        self.assertFalse(is_protected_item("a shiny newbie dagger"))
        self.assertFalse(is_protected_item("a pitchfork"))

        self.assertEqual(can_afford_purchase(200, 50), (True, "ok"))
        self.assertFalse(can_afford_purchase(100, 80)[0])  # below 30g reserve
        self.assertFalse(can_afford_purchase(200, 120)[0])  # >50% spend confirmation
        self.assertIn(">50%", can_afford_purchase(200, 120)[1])

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A little pile of gold coins: you can't carry that many items.",
                "You rise a level!",
                "You junk a shiny newbie dagger.  It vanishes in a puff of smoke!",
                "You have 5 practice sessions remaining.",
            ])
            s.act("get all corpse")
            self.assertTrue(s.bag_full)
            self.assertEqual(s._prioritized_hint(["n"], None, {"hp": 68, "mv": 80}, []), "Bag full -> use 'inventory'")
            s.act("wait")
            self.assertTrue(s.practice_pending)
            s.last_output = "Practice Yard\n   Yard.\n[ Exits: n ]\nYour guildmaster is standing here."
            self.assertEqual(s._prioritized_hint(["n"], None, {"hp": 68, "mv": 80}, []), "Leveled up! -> use 'practice'")
            s.act("junk dagger")
            self.assertFalse(s.bag_full)
            s.act("practice")
            self.assertFalse(s.practice_pending)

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
            ])
            s.last_output = "The Muddy Sewer\n   Mud.\n[ Exits: n e ]\n80H 100M 64V >"
            s._kickoff_state()
            self.assertEqual(s.client.sent, ["score", "inventory"])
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

    def test_dashboard_override_queue_runs_before_hints(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You recall to safety.\n68H 100M 80V >",
                "North Room\n   Desc.\n[ Exits: s ]\n68H 100M 79V >",
            ])
            s.override_queue.parent.mkdir(parents=True, exist_ok=True)
            s.override_queue.write_text("recall\n", encoding="utf-8")
            out = s.autopilot("explore", turns=2, hint_only=True)
            self.assertEqual(s.client.sent, ["recall", "n"])
            self.assertIn("[OVERRIDE #1]", s.live_log.read_text(encoding="utf-8"))
            self.assertIn("HINT adherence: 1/1 (100%)", out)
            self.assertFalse(s.override_queue.exists())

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

    def test_ansi_structural_mob_object_classification(self) -> None:
        from mud_lib.policy import classify_entity_line_ansi

        self.assertEqual(classify_entity_line_ansi("\x1b[32mA glowing widget is here.\x1b[0m"), "object")
        self.assertEqual(classify_entity_line_ansi("\x1b[1;33mA sneaky kobold patrols.\x1b[0m"), "mob")
        self.assertEqual(classify_entity_line_ansi("\x1b[0m\x1b[33mA goblin lurks here.\x1b[0m"), "mob")
        self.assertIsNone(classify_entity_line_ansi("A plain line."))

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.last_raw_output = (
                "Cavern\n   Dark.\n[ Exits: n ]\n"
                "\x1b[32mA strange glowing widget is here.\x1b[0m\n"
                "\x1b[33mA sneaky kobold patrols the hall.\x1b[0m\n"
                "68H 100M 80V >"
            )
            s.last_output = (
                "Cavern\n   Dark.\n[ Exits: n ]\n"
                "A strange glowing widget is here.\n"
                "A sneaky kobold patrols the hall.\n"
                "68H 100M 80V >"
            )
            self.assertEqual(s._unknown_npc_keyword(), "kobold")

    def test_dark_no_torch_backs_out_and_clean_npc_subject(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.light_out = True
            s.last_command = "n"
            s.last_output = "It is pitch black...\nYou don't seem to have a torch.\n50H 100M 80V >"
            self.assertEqual(s._prioritized_hint(["n", "s"], None, {"hp": 50, "mv": 80}, []), "Dark & no torch -> back out via 's'")

            s.light_out = False
            s.last_raw_output = "A Passage\n   Hall.\n[ Exits: n s ]\n\x1b[33mThere is a Cleaning Woman here, trying not be noticed.\x1b[0m"
            s.last_output = "A Passage\n   Hall.\n[ Exits: n s ]\nThere is a Cleaning Woman here, trying not be noticed."
            self.assertEqual(s._unknown_npc_keyword(), "woman")
            s.last_raw_output = "The Great Hall\n   Hall.\n[ Exits: n s ]\n\x1b[33mPeter, the Captain of the Royal Guard, walks around inspecting.\x1b[0m"
            s.last_output = "The Great Hall\n   Hall.\n[ Exits: n s ]\nPeter, the Captain of the Royal Guard, walks around inspecting."
            self.assertEqual(s._unknown_npc_keyword(), "guard")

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

    def test_flee_on_unsafe_mob_consider_combatant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            assert s.memory is not None
            s.level = 6
            s.memory.record_consider("king", "You would need a lot of luck!", level=6)
            self.assertIs(s.memory.is_mob_safe("king", level=6), False)
            # In combat with an unsafe mob -> flee immediately even at healthy HP
            s.last_output = "The Black King slashes you hard.\n70H 100M 80V >"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 70, "mv": 80}, []),
                "Unsafe target (king)! Use 'flee'",
            )
            # Safe mob in room description does not trigger false flee when fighting a safe mob
            s.memory.record_consider("fido", "The perfect match!", level=6)
            s.last_output = (
                "A Street\n   A statue of a king stands here.\n[ Exits: n s ]\n"
                "The beastly fido slashes you.\n70H 100M 80V >"
            )
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 70, "mv": 80}, []),
                "In combat -> use 'kick' or 'wait'",
            )

    def test_light_out_clears_and_bfs_skips_failed_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            assert s.memory is not None
            # light_out clears on 'already using a light' and on entering a lit room
            s._sync_light_from_text("It is pitch black...")
            self.assertTrue(s.light_out)
            s._sync_light_from_text("You're already using a light.")
            self.assertFalse(s.light_out)
            s._sync_light_from_text("It is pitch black...")
            self.assertTrue(s.light_out)
            s._sync_light_from_text("The Temple\n   Marble hall.\n[ Exits: n s ]\n80H 100M 90V >")
            self.assertFalse(s.light_out)

            # BFS skips failed edge 'd' on current room so it doesn't loop under The Dump
            s.memory.ensure_room("Dump", ["d", "n"])
            s.memory.ensure_room("UnderPit", ["w"])
            s.memory.ensure_room("Square", ["e", "s"])
            s.memory.record_move("Dump", "d", "UnderPit")
            s.memory.record_move("Dump", "n", "Square")
            s.memory.record_failure("Dump", "d")
            hint = s.memory.next_step_to_unexplored("Dump")
            self.assertEqual(hint, ("n", "Square"))

            # Neighbor rooms also skip Dump's failed 'd' edge (never route to UnderPit)
            s.memory.ensure_room("CommonSquare", ["n", "s"])
            s.memory.record_move("CommonSquare", "s", "Dump")
            self.assertEqual(s.memory.next_step_to_unexplored("CommonSquare"), ("s", "Square"))

            # 'Are you mad!?' marks mob unsafe
            self.assertIs(s.memory.record_consider("worker", "Are you mad!?", level=6), False)
            self.assertIs(s.memory.is_mob_safe("worker", level=6), False)

            # Multi-word mob key matches full name in room text, but emits single-word keyword
            s.memory.record_consider("beastly fido", "The perfect match!", level=6)
            s.memory.record_mob_role("beastly fido", "monster", "neutral")
            s.last_raw_output = "The Common Square\n   Square.\n[ Exits: n s ]\n\x1b[33mA beastly fido is mucking.\x1b[0m\n"
            s.last_output = "The Common Square\n   Square.\n[ Exits: n s ]\nA beastly fido is mucking.\n"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 80, "mv": 80}, []),
                "Safe XP target -> use 'kill fido'",
            )

    @staticmethod
    def _telnet_from_socket(sock: socket.socket) -> TelnetClient:
        c = TelnetClient.__new__(TelnetClient)
        sock.setblocking(False)
        c.sock = sock
        c.closed = False
        c.last_raw = ""
        c.iac_state = {"in_sb": False, "sb_iac": False, "pending_iac": False, "iac_skip": 0}
        return c

    def test_replay_read_turn_debounce_and_split_iac(self) -> None:
        client_sock, peer_sock = socket.socketpair()
        client = self._telnet_from_socket(client_sock)
        try:
            def server() -> None:
                # Split IAC WILL ECHO + ANSI green room line across two packets within debounce window
                peer_sock.sendall(b"\xff\xfb\x01\x1b[32mA Green Stone\x1b[0m\r\n")
                time.sleep(0.03)
                peer_sock.sendall(b"[ Exits: n ]\r\n80H 100M 90V > ")
                time.sleep(0.18)
                # Trailing packet with partial EOF
                peer_sock.sendall(b"Goodbye!")
                peer_sock.close()

            t = threading.Thread(target=server, daemon=True)
            t.start()
            turn1 = client.read_turn(debounce=0.08, max_wait=1.0)
            self.assertIn("A Green Stone", turn1)
            self.assertIn("[ Exits: n ]", turn1)
            self.assertNotIn("\x1b[32m", turn1)
            self.assertIn("\x1b[32m", client.last_raw)

            turn2 = client.read_turn(debounce=0.08, max_wait=1.0)
            self.assertEqual(turn2, "Goodbye!")
            self.assertTrue(client.closed)
            t.join(timeout=1.0)
        finally:
            client.close()
            peer_sock.close()

    def test_replay_login_tbamud_flows(self) -> None:
        # 1) Normal existing-player login
        c1, p1 = socket.socketpair()
        client1 = self._telnet_from_socket(c1)
        sent1: list[str] = []
        try:
            def server_login() -> None:
                p1.settimeout(2.0)
                prompts = [
                    b"By what name do you wish to be known? ",
                    b"Password: ",
                    b"*** PRESS RETURN: ",
                    b"Make your choice: ",
                ]
                for prompt in prompts:
                    p1.sendall(prompt)
                    buf = b""
                    while b"\n" not in buf:
                        buf += p1.recv(1024)
                    sent1.append(buf.decode().strip())
                p1.sendall(b"The Temple Of Midgaard\r\n[ Exits: n s ]\r\n80H 100M 90V > ")

            t = threading.Thread(target=server_login, daemon=True)
            t.start()
            opening = login_tbamud(client1, "Agy", "secret", "w", log_fn=lambda _: None)
            t.join(timeout=2.0)
            self.assertEqual(sent1, ["Agy", "secret", "", "1"])
            self.assertIn("The Temple Of Midgaard", opening)
        finally:
            client1.close()
            p1.close()

        # 2) Wrong password raises RuntimeError
        c2, p2 = socket.socketpair()
        client2 = self._telnet_from_socket(c2)
        try:
            def server_wrong_pw() -> None:
                p2.settimeout(2.0)
                p2.sendall(b"Password: ")
                p2.recv(1024)
                p2.sendall(b"Wrong password.\r\n")

            t2 = threading.Thread(target=server_wrong_pw, daemon=True)
            t2.start()
            with self.assertRaises(RuntimeError):
                login_tbamud(client2, "Agy", "badpass", "w", log_fn=lambda _: None)
            t2.join(timeout=2.0)
        finally:
            client2.close()
            p2.close()

        # 3) Reconnecting sends 'look'
        c3, p3 = socket.socketpair()
        client3 = self._telnet_from_socket(c3)
        try:
            def server_reconnect() -> None:
                p3.settimeout(2.0)
                p3.sendall(b"Reconnecting.\r\n")
                cmd = p3.recv(1024).decode().strip()
                assert cmd == "look"
                p3.sendall(b"The Temple Square\r\n[ Exits: n s ]\r\n80H 100M 90V > ")

            t3 = threading.Thread(target=server_reconnect, daemon=True)
            t3.start()
            out = login_tbamud(client3, "Agy", "secret", "w", log_fn=lambda _: None)
            t3.join(timeout=2.0)
            self.assertIn("The Temple Square", out)
        finally:
            client3.close()
            p3.close()

    def test_replay_multistep_goto_auto_open_and_locked_abort(self) -> None:
        hallway_key = "Hallway | A stone hallway. [e,s]"
        vault_key = "Target Vault | A gleaming vault. [w]"
        # 1) Multi-step goto auto-opens closed gate mid-route and arrives at target
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Hallway\n   A stone hallway.\n[ Exits: e s ]\n80H 100M 88V >",
                "The gate seems to be closed.",
                "Okay.",
                "Target Vault\n   A gleaming vault.\n[ Exits: w ]\n80H 100M 87V >",
            ])
            assert s.memory is not None
            s.memory.ensure_room(hallway_key, ["e", "s"])
            s.memory.ensure_room(vault_key, ["w"])
            s.memory.record_move(s.current_room, "n", hallway_key)
            s.memory.record_move(hallway_key, "e", vault_key)
            out = s.goto("Target Vault")
            self.assertIn(f"Arrived at {vault_key} via n,e.", out)
            self.assertEqual(s.client.sent, ["n", "e", "open gate e", "e"])

        # 2) Multi-step goto aborts on locked door at step 2 and records failure on Hallway
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Hallway\n   A stone hallway.\n[ Exits: e s ]\n80H 100M 88V >",
                "The gate seems to be closed.",
                "It seems to be locked.",
            ])
            assert s.memory is not None
            s.memory.ensure_room(hallway_key, ["e", "s"])
            s.memory.ensure_room(vault_key, ["w"])
            s.memory.record_move(s.current_room, "n", hallway_key)
            s.memory.record_move(hallway_key, "e", vault_key)
            out = s.goto("Target Vault")
            self.assertIn("Stopped goto 'Target Vault'", out)
            self.assertIn("e", s.memory.data["rooms"][hallway_key]["failed"])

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

    def test_combat_markers_low_hp_flee_and_kick_pacing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.max_hp = 80
            # Miss-kick text keeps combat active instead of falling through to sleep/move
            s.last_output = "Your beautiful full-circle kick misses the massive Minotaur by a mile.\n60H 100M 80V >"
            self.assertTrue(is_in_combat(s.last_output))
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 60, "mv": 80}, []),
                "In combat -> use 'kick' or 'wait'",
            )
            # After sending kick, alternate with wait so kicks don't stack in server queue
            s.last_command = "kick"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 60, "mv": 80}, []),
                "Combat round -> use 'wait'",
            )
            # Low-HP threshold (40% of 80 = 32 HP) triggers flee even for un-considered mobs
            s.last_command = "wait"
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 32, "mv": 80}, []),
                "HP critical! Use 'flee'",
            )

    def test_dashboard_tracks_equipment_and_inventory_tabs(self) -> None:
        import dashboard
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are using:\n<wielded>            a warhammer\n",
                "You are carrying:\na canteen\n( 4) a mushroom\n",
            ])
            s.act("eq")
            s.act("inventory")
            s.memory.save()
            state = dashboard.load_dashboard_state(s.memory.path, s.live_log)
            self.assertIn("a warhammer", state["equipment"])
            self.assertIn("a canteen", state["inventory"])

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

    def test_first_encounter_look_and_llm_role_classification(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Easy.",
                "His features are worn with hard work and his expression is one of a peaceful man leading a simple life.",
                "The perfect match!",
                "A mangy, rabid forest wolf bares its fangs.",
                "He looks pretty mean, and you imagine he'd do anything for money.",
                "He looks pretty mean, and you imagine he'd do anything for money.",
            ])
            s.last_output = "A Small Path\n   Forest.\n[ Exits: s w ]\nJohn the Lumberjack is here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Unknown NPC -> use 'consider lumberjack'")
            s.act("consider lumberjack")
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Inspect NPC -> use 'look lumberjack'")
            with mock.patch.object(llm_mod, "classify_npc_role_apfel", return_value=("peaceful", "good")) as m_cls:
                s.act("look lumberjack")
                m_cls.assert_called_once()
            self.assertEqual(s.memory.get_mob_role("lumberjack"), "peaceful")
            # Peaceful NPC is skipped on subsequent turns (no kill hint)
            s.last_output = "A Small Path\n   Forest.\n[ Exits: s w ]\nJohn the Lumberjack is here."
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

            # Monster role proceeds to kill
            s.last_output = "A Small Path\n   Forest.\n[ Exits: s w ]\nA mangy wolf growls here."
            s.act("consider wolf")
            with mock.patch.object(llm_mod, "classify_npc_role_apfel", return_value=("monster", "neutral")):
                s.act("look wolf")
            s.last_output = "A Small Path\n   Forest.\n[ Exits: s w ]\nA mangy wolf growls here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Safe XP target -> use 'kill wolf'")

            # Role-only entry without 'safe' key does not raise KeyError in is_mob_safe()
            s.memory.record_mob_role("mushroom", "peaceful", "neutral")
            self.assertIsNone(s.memory.is_mob_safe("mushroom", level=6))

            # Mercenary in Midgaard bypasses LLM role classification and is stored friendly
            s.memory.record_mob_role("mercenary", "monster", "neutral")
            s.current_room = "The Dark Alley | The alley continues east. [e,s,w]"
            with mock.patch.object(
                llm_mod, "classify_npc_role_apfel", side_effect=AssertionError("LLM must not classify protected NPC")
            ):
                s.act("look mercenary")
            self.assertEqual(s.memory.get_mob_role("mercenary"), "peaceful")

            # Outside Midgaard, stored friendly role is ignored and mercenary is reclassified
            s.current_room = "A Trail In The Forest | Trees. [e,w]"
            with mock.patch.object(llm_mod, "classify_npc_role_apfel", return_value=("monster", "neutral")) as m_cls:
                s.act("look mercenary")
                m_cls.assert_called_once()
            self.assertEqual(s.memory.get_mob_role("mercenary"), "monster")

    def test_unlearned_kick_switches_to_wait_until_practiced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The beastly fido hits you.\nYou have no idea how.\n20H 100M 80V >",
                "You practice for a while...",
            ])
            s.max_hp = 25
            s.last_output = "The beastly fido hits you.\n20H 100M 80V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 20, "mv": 80}, []), "In combat -> use 'kick' or 'wait'")
            s.act("kick")
            self.assertFalse(s.has_kick)
            self.assertEqual(s._prioritized_hint([], None, {"hp": 20, "mv": 80}, []), "Combat round -> use 'wait'")
            s.act("practice kick")
            self.assertTrue(s.has_kick)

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

    def test_atm_banking_and_weapon_upgrade_reflex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You deposit 450 coins.",
                "You withdraw 721 coins.",
                "The weaponsmith tells you, 'That costs just 791 coins.'\nYou now have a long sword.",
            ])
            s.gold = 550
            s.last_output = "The Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\nAn automatic teller machine has been installed in the wall here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Bank excess gold -> use 'deposit 450'")
            s.act("deposit 450")
            self.assertEqual(s.bank_gold, 450)
            self.assertEqual(s.gold, 100)
            self.assertEqual(s.memory.data["bank_gold"], 450)

            # Once gold + bank_gold >= 821 (791 + 30 reserve), ATM hints withdraw
            s.gold = 400
            s.bank_gold = 450
            s.last_output = "The Temple Of Midgaard\n   Marble.\n[ Exits: n s ]\nAn automatic teller machine has been installed in the wall here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Upgrade ready (850g) -> use 'withdraw 421'")
            s.gold = 100
            s.bank_gold = 750
            s.act("withdraw 721")
            self.assertEqual(s.gold, 821)
            self.assertEqual(s.bank_gold, 29)
            self.assertTrue(s._upgrade_withdraw_active)
            # Does not re-deposit withdrawn upgrade gold at ATM
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

            # At Weapon Shop with >= 821g, hints buying long sword
            s.last_output = "The Weapon Shop\n   Swords.\n[ Exits: s ]\nA weaponsmith is standing here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Upgrade weapon -> use 'buy long sword'")
            s.act("buy long sword")
            self.assertTrue(s.has_long_sword)
            self.assertFalse(s._upgrade_withdraw_active)

    def test_bag_full_progresses_from_inventory_to_sell_or_junk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A wooden club: you can't carry that many items.",
                "You are carrying:\na canteen\n( 2) the teleporter\na wooden club\n",
                "You junk a wooden club.  It vanishes in a puff of smoke!",
                "A mushroom: you can't carry that many items.",
                "You are carrying:\na canteen\na mushroom\n",
                "The weaponsmith tells you, 'Here, you can have 2 coins for that.'",
                "A wooden club: you can't carry that many items.",
            ])
            s.act("get club")
            self.assertTrue(s.bag_full)
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Bag full -> use 'inventory'")
            s.act("inventory")
            # Skips protected canteen/teleporter and picks unprotected club -> junk
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Bag full -> use 'junk club'")
            s.act("junk club")
            self.assertFalse(s.bag_full)

            # At a shop, picks sell <item>
            s.act("get mushroom")
            s.act("inventory")
            s.last_output = "The Weapon Shop\n   Swords.\n[ Exits: s ]\nA weaponsmith is standing here."
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Bag full at shop -> use 'sell mushroom'")
            s.act("sell mushroom")
            self.assertFalse(s.bag_full)
            self.assertEqual(s.bag_items, [])

            # Re-triggering bag_full clears stale bag_items so it runs inventory fresh
            s.bag_items = ["a nonexistent dagger"]
            s.act("get club")
            self.assertTrue(s.bag_full)
            self.assertEqual(s.bag_items, [])

    def test_auto_open_and_hint_handle_arbitrary_door_noun_like_rock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The rock seems to be closed.",
                "Okay.",
                "Deep Cavern\n   Dark.\n[ Exits: u ]\n95H 100M 68V >",
            ])
            s.act("d")
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Door closed -> use 'open rock d'")
            s.auto_open_door_if_closed("d")
            self.assertEqual(s.client.sent, ["d", "open rock d", "d"])
            self.assertEqual(s.current_room, "Deep Cavern | Dark. [u]")

    def test_stunned_at_zero_hp_waits_for_regen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.last_output = "0H 100M 56V >\nAll you can do right now is think about the stars!\n0H 100M 56V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 0, "mv": 56}, []), "Stunned (0 HP) -> use 'wait'")

            s.last_raw_output = "A Cave\n   Smoke.\n[ Exits: n s w ]\n\x1b[33mThe scaled basilisk crawls towards you slowly.\x1b[0m\n95H 100M 50V >"
            s.last_output = "A Cave\n   Smoke.\n[ Exits: n s w ]\nThe scaled basilisk crawls towards you slowly.\n95H 100M 50V >"
            self.assertEqual(s._unknown_npc_keyword(), "basilisk")

            # 'In your dreams, or what?' syncs position to sleeping and avoids movement hints
            s._sync_position_from_text("In your dreams, or what?")
            self.assertEqual(s.position, "sleeping")
            s.max_hp = 95
            s.last_output = "In your dreams, or what?\n78H 100M 94V >"
            self.assertEqual(s._prioritized_hint(["s"], None, {"hp": 78, "mv": 94}, []), "Recovered -> use 'wake'")

            # Repeated pitch-black rooms recall when teleporter is carried, else escape via a mapped exit
            s.position = "standing"
            s.light_out = True
            s._dark_backouts = 3
            s.last_output = "It is pitch black...\n95H 100M 90V >"
            s.has_teleporter = True
            self.assertEqual(s._prioritized_hint([], None, {"hp": 95, "mv": 90}, []), "Dark & stuck -> use 'recall'")
            s.has_teleporter = False
            self.assertEqual(s._prioritized_hint([], None, {"hp": 95, "mv": 90}, []), "Dark & stuck -> use 'n'")

            # Repeated hold-torch failure sets need_light_buy and triggers recover -> General Store -> buy torch
            s2 = self._make_session(tmp, [
                "You don't seem to have a torch.",
                "General Store\n   Store.\n[ Exits: s ]\n95H 100M 90V >",
                "The grocer tells you, 'That'll be 15 coins, please.'\nYou now have a torch.",
                "You light a torch and hold it.",
            ])
            s2.gold = 50
            s2.memory.ensure_room("The General Store [s]", ["s"])
            s2.memory.record_move(s2.current_room, "e", "The General Store [s]")
            s2.light_out = True
            s2._dark_backouts = 2
            s2.act("hold torch")
            self.assertTrue(s2.need_light_buy)
            s2.light_out = False
            s2.last_output = "The Temple Square\n   Square.\n[ Exits: n e ]\n95H 100M 90V >"
            self.assertEqual(s2._prioritized_hint([], None, {"hp": 95, "mv": 90}, []), "Out of light -> use 'recover'")
            s2.recover()
            self.assertFalse(s2.need_light_buy)
            self.assertIn("buy torch", s2.client.sent)
            self.assertIn("hold torch", s2.client.sent)

    def test_bakery_bag_full_venison_dark_backout_and_dragon_keyword(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "It is pitch black...",
                "The Alchemist's Room\n   Bottles.\n[ Exits: d n w ]\n95H 100M 50V >",
            ])
            s.memory.ensure_room("The Alchemist's Room | Bottles. [d,n,w]", ["d", "n", "w"])
            s.current_room = "The Alchemist's Room | Bottles. [d,n,w]"
            s.act("d")
            s.act("u")
            self.assertIn("d", s.memory.data["rooms"]["The Alchemist's Room | Bottles. [d,n,w]"]["failed"])

            # 'Someone's little pet dragon has gotten loose, and is sniffing' -> 'dragon'
            s.last_raw_output = "The Alchemist's Room\n   Bottles.\n[ Exits: d n w ]\n\x1b[33mSomeone's little pet dragon has gotten loose, and is sniffing about here.\x1b[0m\n"
            s.last_output = "The Alchemist's Room\n   Bottles.\n[ Exits: d n w ]\nSomeone's little pet dragon has gotten loose, and is sniffing about here.\n"
            self.assertEqual(s._unknown_npc_keyword(), "dragon")

            # _find_edible_keyword recognizes venison
            from mud_mcp import _find_edible_keyword
            self.assertEqual(_find_edible_keyword("a piece of venison\n"), "venison")

            # One-way dark drop where back-out says 'Alas, you cannot go that way...' escapes via another mapped exit
            s.light_out = True
            s.last_output = "Alas, you cannot go that way...\n95H 100M 45V >"
            self.assertEqual(s._prioritized_hint([], None, {"hp": 95, "mv": 45}, []), "Dark & stuck -> use 'n'")

            # Buying a new light swaps out an already-equipped light cleanly
            s3 = self._make_session(tmp, [
                "General Store\n   Store.\n[ Exits: s ]\n95H 100M 90V >",
                "The grocer tells you, 'That'll be 15 coins, please.'\nYou now have a torch.",
                "You're already using a light.",
                "You stop using a torch.",
                "You light a torch and hold it.",
            ])
            s3.gold = 50
            s3.need_light_buy = True
            s3.memory.ensure_room("The General Store [s]", ["s"])
            s3.memory.record_move(s3.current_room, "e", "The General Store [s]")
            s3.recover()
            self.assertFalse(s3.need_light_buy)
            self.assertEqual(s3.client.sent[-3:], ["hold torch", "remove torch", "hold torch"])

            # One-way dark drop records failed exit on parent room so BFS never re-enters it
            s4 = self._make_session(tmp, [
                "It is pitch black...",
                "Alas, you cannot go that way...",
            ])
            s4.memory.ensure_room("Practice Yard [d,n]", ["d", "n"])
            s4.current_room = "Practice Yard [d,n]"
            s4.act("d")
            s4.act("u")
            self.assertIn("d", s4.memory.data["rooms"]["Practice Yard [d,n]"]["failed"])

            # Peacekeeper 'ready' does not trigger 'read sign', and already-read signs are skipped
            s4.last_output = "The Reception\n   Reception.\n[ Exits: n d ]\nA Peacekeeper is standing here, ready to jump in at the first sign of trouble."
            self.assertIsNone(s4._prioritized_hint([], None, {}, []))
            s4.last_output = "The Temple Square\n   Square.\n[ Exits: n s ]\nA sign says read me."
            self.assertEqual(s4._prioritized_hint([], None, {}, []), "Unread sign -> use 'read sign'")
            s4.memory.record_snippet(s4.current_room, "read sign: Welcome.")
            self.assertIsNone(s4._prioritized_hint([], None, {}, []))

    def test_ask_openai_falls_back_on_501(self) -> None:
        import io
        import json
        import urllib.error
        from email.message import Message
        from unittest import mock
        from mud_lib.llm import ask_openai

        seen_formats: list[str | None] = []

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=60):
            payload = json.loads(req.data.decode("utf-8"))
            fmt = payload.get("response_format", {}).get("type") if "response_format" in payload else None
            seen_formats.append(fmt)
            if fmt == "json_schema":
                raise urllib.error.HTTPError(req.full_url, 501, "Not Implemented", Message(), None)
            body = {"choices": [{"message": {"content": '{"thought": "go north", "command": "n", "note": ""}'}}]}
            return _FakeResp(json.dumps(body).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            thought, cmd, note = ask_openai("http://127.0.0.1:11434/v1/chat/completions", "qwen3.5:9b", "prompt")

        self.assertEqual(seen_formats, ["json_schema", "json_object"])
        self.assertEqual((thought, cmd, note), ("go north", "n", ""))

    def test_ask_openai_supports_ollama_api_chat(self) -> None:
        import io
        import json
        from unittest import mock
        from mud_lib.llm import ask_openai

        captured: list[dict] = []

        class _FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(req, timeout=120):
            captured.append(json.loads(req.data.decode("utf-8")))
            body = {"message": {"content": '{"thought": "go east", "command": "e", "note": ""}'}, "done_reason": "stop"}
            return _FakeResp(json.dumps(body).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            thought, cmd, note = ask_openai("http://127.0.0.1:11434/api/chat", "qwen3.5:9b", "prompt")

        self.assertEqual(len(captured), 1)
        self.assertFalse(captured[0]["think"])
        self.assertFalse(captured[0]["stream"])
        self.assertIn("format", captured[0])
        self.assertEqual((thought, cmd, note), ("go east", "e", ""))

    def test_skill_registry_priority_and_skills(self) -> None:
        from mud_lib.skills import (
            BankingAndUpgradeSkill,
            InventoryCleanupSkill,
            SkillContext,
            SkillRegistry,
        )

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            reg = SkillRegistry([InventoryCleanupSkill(), BankingAndUpgradeSkill()])
            self.assertEqual([sk.name for sk in reg.skills], ["banking_and_upgrade", "inventory_cleanup"])

            # BankingAndUpgradeSkill wins at ATM over InventoryCleanupSkill
            s.gold = 300
            s.bag_full = True
            s.bag_items = ["a rusty dagger"]
            ctx = SkillContext(lower="an automatic teller machine is here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(reg.first_hint(s, ctx), "Bank excess gold -> use 'deposit 200'")

            # Outside ATM, InventoryCleanupSkill skips protected items and junks/sells junk
            s.bag_items = ["a glowing lantern", "a rusty dagger"]
            ctx_shop = SkillContext(lower="the weaponsmith stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(reg.first_hint(s, ctx_shop), "Bag full at shop -> use 'sell dagger'")

    def test_corpse_practice_and_needs_recovery_skills(self) -> None:
        from mud_lib.skills import CorpseAndPracticeSkill, DEFAULT_SKILLS, NeedsRecoverySkill, SkillContext

        self.assertEqual(
            [sk.name for sk in DEFAULT_SKILLS.skills],
            [
                "light_management",
                "teleporter_pickup",
                "corpse_loot",
                "corpse_sac",
                "guildmaster_practice",
                "banking_and_upgrade",
                "inventory_cleanup",
                "needs_recovery",
                "east_gate_closed",
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            corpse_skill = CorpseAndPracticeSkill()
            self.assertEqual(
                corpse_skill.hint(s, SkillContext(lower="a fido is dead! r.i.p.", in_combat=False, stats={}, failed=[])),
                "Loot corpse -> use 'get all corpse'",
            )
            s.practice_pending = True
            self.assertEqual(
                corpse_skill.hint(s, SkillContext(lower="the guildmaster watches you.", in_combat=False, stats={}, failed=[])),
                "Leveled up! -> use 'practice'",
            )
            recovery_skill = NeedsRecoverySkill()
            s.thirsty = True
            s.current_room = "Temple Square"
            self.assertEqual(
                recovery_skill.hint(s, SkillContext(lower="temple square", in_combat=False, stats={}, failed=[])),
                "Solve thirst -> use 'drink fountain'",
            )

    def test_autopilot_sleeping_guardrail_skips_llm(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are sleeping.\n21H 100M 95V >",
            ])
            s.position = "sleeping"
            s.max_hp = 105
            s.last_output = "In your dreams, or what?\n21H 100M 95V >"
            with mock.patch("mud_lib.llm.ask_apfel_cli", side_effect=AssertionError("LLM should not be called while sleeping")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("guardrail:", out)
            self.assertEqual(s.client.sent, [])

    def test_bakery_no_money_sets_cooldown_and_stops_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The baker tells you, 'If you have no money, you'll have to go!'\n55H 100M 95V >",
            ])
            s.hungry = True
            s.food_status = "none"
            s.current_room = "The Bakery [s]"
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.act("buy 2 danish")
            self.assertTrue(s._recover_hunger_failed)
            self.assertGreater(s._recover_hunger_cooldown, 0)
            self.assertIsNone(s._recovery_hint())

    def test_atm_withdraws_pocket_money_when_low_gold(self) -> None:
        from mud_lib.skills import BankingAndUpgradeSkill, SkillContext

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.gold = 0
            s.bank_gold = 500
            s.has_long_sword = True
            ctx = SkillContext(lower="an automatic teller machine is here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(BankingAndUpgradeSkill().hint(s, ctx), "Low pocket gold (0g) -> use 'withdraw 100'")

    def test_sell_extra_weapon_at_shop_without_bag_full(self) -> None:
        from mud_lib.skills import InventoryCleanupSkill, SkillContext

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.bag_full = False
            s.has_long_sword = True
            s.bag_items = ["a glowing lantern", "a warhammer"]
            ctx = SkillContext(lower="the weaponsmith stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Extra weapon at shop -> use 'sell warhammer'")

    def test_recover_checks_atm_balance_and_withdraws_when_bank_gold_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The Temple Of Midgaard\n[ Exits: d ]\nAn automatic teller machine has been installed in the wall here.\n60H 100M 90V >",
                "Your current balance is 1362 coins.\n60H 100M 90V >",
                "You withdraw 100 coins.\n60H 100M 90V >",
                "The Bakery\n[ Exits: s ]\n60H 100M 90V >",
                "You now have 2 danish.\n60H 100M 90V >",
                "You eat the danish.\n60H 100M 90V >",
            ])
            s.hungry = True
            s.food_status = "none"
            s.gold = 0
            s.bank_gold = 0
            s.current_room = "Main Street [n,e,s,w]"
            s.memory.ensure_room("Main Street [n,e,s,w]", ["n", "e", "s", "w"])
            s.memory.ensure_room("The Temple Of Midgaard [d]", ["d"])
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move("Main Street [n,e,s,w]", "w", "The Temple Of Midgaard [d]")
            s.memory.record_move("The Temple Of Midgaard [d]", "e", "Main Street [n,e,s,w]")
            s.memory.record_move("Main Street [n,e,s,w]", "n", "The Bakery [s]")
            out = s.recover()
            self.assertIn("balance", s.client.sent)
            self.assertIn("withdraw 100", s.client.sent)
            self.assertIn("buy 2 danish", s.client.sent)
            self.assertIn("eat danish", out)

    def test_load_skills_from_dir_declarative_json(self) -> None:
        import json
        from mud_lib.skills import SkillContext, load_skills_from_dir

        with tempfile.TemporaryDirectory() as tmp:
            skills_dir = pathlib.Path(tmp) / "skills"
            skills_dir.mkdir()
            (skills_dir / "custom.json").write_text(json.dumps({
                "kind": "recipe",
                "name": "ferry_ticket",
                "priority": 15,
                "in_combat": False,
                "room_contains": "harbor",
                "text_contains": ["ferryman"],
                "hint": "Board ferry -> use 'buy ticket'",
            }))
            (skills_dir / "banking.json").write_text(json.dumps({
                "kind": "banking_config",
                "pocket_min": 50,
                "pocket_target": 150,
            }))
            reg = load_skills_from_dir(skills_dir)
            s = self._make_session(tmp, [])
            s.current_room = "The Harbor [n]"
            ctx = SkillContext(lower="the ferryman waits here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(reg.first_hint(s, ctx), "Board ferry -> use 'buy ticket'")
            # Respects failed list
            ctx_failed = SkillContext(lower="the ferryman waits here.", in_combat=False, stats={}, failed=["buy ticket"])
            self.assertIsNone(reg.first_hint(s, ctx_failed))
            # Uses banking_config overrides
            s.gold = 40
            s.bank_gold = 300
            ctx_atm = SkillContext(lower="an automatic teller machine is here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(reg.first_hint(s, ctx_atm), "Low pocket gold (40g) -> use 'withdraw 110'")

    def test_unknown_npc_consider_guardrail_skips_llm(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You would have to be crazy to fight him!\n105H 100M 95V >",
            ])
            s.current_room = "A Dark Path [e,w]"
            s.memory.ensure_room("A Dark Path [e,w]", ["e", "w"])
            s.last_output = "A Dark Path\n[ Exits: e w ]\nA pit fiend stands here.\n105H 100M 95V >"
            with mock.patch("mud_lib.llm.ask_apfel_cli", side_effect=AssertionError("LLM should not be called before consider")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("consider fiend", s.client.sent)
            self.assertIn("guardrail:", out)

    def test_severe_hit_single_turn_drop_and_panic_flee_retry(self) -> None:
        from mud_lib.parser import is_in_combat

        self.assertTrue(is_in_combat("A pit fiend massacres you!"))
        self.assertTrue(is_in_combat("PANIC! You couldn't escape!"))
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "A pit fiend hits you very hard.\n64H 100M 95V >",
                "PANIC! You couldn't escape!\n64H 100M 95V >",
            ])
            s.max_hp = 105
            s.last_output = "105H 100M 95V >"
            s.act("e")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 64, "max_hp": 105}, []), "Severe hit (-41 HP)! Use 'flee'")
            s.act("flee")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 64, "max_hp": 105}, []), "Flee failed! Retry 'flee'")

    def test_death_location_telemetry_persisted_and_surfaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The pit fiend massacres you!\nYou are dead! Sorry...\n1H 100M 95V >",
            ])
            s.current_room = "The Circle Of Stones [e]"
            s.memory.ensure_room("The Circle Of Stones [e]", ["e"])
            s.act("flee")
            self.assertIsNotNone(s.last_death)
            self.assertEqual(s.last_death["room"], "The Circle Of Stones [e]")
            self.assertEqual(s.last_death["cmd"], "flee")
            self.assertIn("massacres you", s.last_death["killer_hint"])
            self.assertIn("Recent Deaths:", s.map_summary())
            self.assertIn("The Circle Of Stones [e]", s.map_summary())

    def test_death_telemetry_survives_respawn_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The pit fiend massacres you!\nYou are dead! Sorry...\n1H 100M 95V >",
                "Make your choice: ",
                "The Temple Of Midgaard\n[ Exits: n e s w d ]\n90H 100M 80V >",
            ])
            s.current_room = "A Dark Path [e,w]"
            s.has_teleporter = True
            s.bag_items = ["the teleporter"]
            s.act("flee")
            self.assertTrue(s._death_this_act)
            self.assertFalse(s.has_teleporter)
            self.assertEqual(s.bag_items, [])
            s.act("1")
            self.assertFalse(s._death_this_act)
            self.assertIsNotNone(s.last_death)
            self.assertEqual(s.last_death["room"], "A Dark Path [e,w]")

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

    def test_propose_skills_mining_and_gates(self) -> None:
        import json
        from propose_skills import (
            gate_candidate_with_replay,
            mine_gameplay_patterns,
            propose_recipe_dry_run,
            validate_candidate_recipe,
        )

        with tempfile.TemporaryDirectory() as tmp:
            log_path = pathlib.Path(tmp) / "gameplay.jsonl"
            rows = [
                {"room": "The Grunting Boar [w]", "cmd": "n", "hint": None, "output": "Alas, you cannot go that way..."},
                {"room": "The Grunting Boar [w]", "cmd": "n", "hint": None, "output": "Alas, you cannot go that way..."},
                {"room": "The Grunting Boar [w]", "cmd": "n", "hint": None, "output": "Alas, you cannot go that way..."},
            ]
            log_path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            patterns = mine_gameplay_patterns(log_path, min_count=3)
            self.assertEqual(len(patterns), 1)
            self.assertEqual(patterns[0]["count"], 3)
            spec = propose_recipe_dry_run(patterns[0])
            ok_schema, reason = validate_candidate_recipe(spec, {"corpse_loot"})
            self.assertTrue(ok_schema, reason)
            ok_replay, reason = gate_candidate_with_replay(spec, patterns[0])
            self.assertTrue(ok_replay, reason)
            # Duplicate name or unsafe priority is rejected
            bad_ok, _ = validate_candidate_recipe({**spec, "name": "corpse_loot"}, {"corpse_loot"})
            self.assertFalse(bad_ok)
            # Recall/teleport recipes must gate on carrying the teleporter
            recall_bad, reason = validate_candidate_recipe({**spec, "name": "recall_gate", "hint": "Leave -> use 'recall'"}, {"corpse_loot"})
            self.assertFalse(recall_bad)
            self.assertIn("requires_attr", reason)
            recall_ok, reason = validate_candidate_recipe(
                {**spec, "name": "recall_gate", "hint": "Leave -> use 'recall'", "requires_attr": "has_teleporter"},
                {"corpse_loot"},
            )
            self.assertTrue(recall_ok, reason)

    def test_jsonl_rotation_and_dashboard_recent_runs(self) -> None:
        import json
        from dashboard import load_dashboard_state
        from mud_lib.session import rotate_file_if_needed

        with tempfile.TemporaryDirectory() as tmp:
            runs = pathlib.Path(tmp) / "runs"
            runs.mkdir()
            s = MudSession(runs_dir=runs, max_jsonl_bytes=50, jsonl_backups=2, code_version="t")
            s.log_gameplay_step({"step": 1, "output": "x" * 60})
            s.log_gameplay_step({"step": 2, "output": "y"})
            self.assertTrue((runs / "gameplay.jsonl.1").exists())
            self.assertTrue((runs / "gameplay.jsonl").exists())

            summaries = runs / "summaries.jsonl"
            summaries.write_text(json.dumps({"timestamp": "2026-12-23", "model": "apfel-cli", "xp_gain": 145, "xp_per_min": 90.0}) + "\n", encoding="utf-8")
            rotate_file_if_needed(summaries, max_bytes=10, backups=2)
            self.assertTrue((runs / "summaries.jsonl.1").exists())

            mem = pathlib.Path(tmp) / "mem.json"
            mem.write_text(json.dumps({"rooms": {}, "notes": []}), encoding="utf-8")
            summaries.write_text(json.dumps({"timestamp": "2026-12-23T15:00", "model": "apfel-cli", "xp_gain": 145, "xp_per_min": 90.0}) + "\n", encoding="utf-8")
            state = load_dashboard_state(mem, runs / "live.log")
            self.assertEqual(len(state["recent_runs"]), 1)
            self.assertEqual(state["recent_runs"][0]["xp_gain"], 145)

    def test_recover_rests_first_when_exhausted_and_skips_blocked_goto(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You go to sleep.\n90H 100M 9V >",
            ])
            s.hungry = True
            s.food_status = "none"
            s.current_room = "Main Street [n,s]"
            s.memory.ensure_room("Main Street [n,s]", ["n", "s"])
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move("Main Street [n,s]", "n", "The Bakery [s]")
            s.last_output = "90H 100M 3V >"
            out = s.recover()
            self.assertEqual(s.client.sent, ["sleep"])
            self.assertIn("sleep", out)

    def test_cooldown_decrements_once_per_macro_not_per_goto_step(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Room A\n[ Exits: e w ]\n80H 100M 50V >",
                "Room B\n[ Exits: e w ]\n80H 100M 49V >",
                "Room C\n[ Exits: w ]\n80H 100M 48V >",
            ])
            s._recover_hunger_failed = True
            s._recover_hunger_cooldown = 12
            s.current_room = "Start [e]"
            s.memory.ensure_room("Start [e]", ["e"])
            s.memory.ensure_room("Room A [e,w]", ["e", "w"])
            s.memory.ensure_room("Room B [e,w]", ["e", "w"])
            s.memory.ensure_room("Room C [w]", ["w"])
            s.memory.record_move("Start [e]", "e", "Room A [e,w]")
            s.memory.record_move("Room A [e,w]", "e", "Room B [e,w]")
            s.memory.record_move("Room B [e,w]", "e", "Room C [w]")
            s.goto("Room C")
            self.assertEqual(s._recover_hunger_cooldown, 12)

    def test_goto_aborts_on_low_mv_or_exhaustion_without_blacklisting_exit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are too exhausted.\n80H 100M 0V >",
            ])
            s.current_room = "Start [e]"
            s.memory.ensure_room("Start [e]", ["e"])
            s.memory.ensure_room("Dest [w]", ["w"])
            s.memory.record_move("Start [e]", "e", "Dest [w]")
            s.last_output = "80H 100M 20V >"
            arrived, msg = s._goto_target("Dest")
            self.assertFalse(arrived)
            self.assertIn("exhausted", msg.lower())
            self.assertNotIn("e", s.memory.data["rooms"]["Start [e]"].get("failed", []))

    def test_sleeping_does_not_wake_for_unreachable_hunger_or_low_mv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.position = "sleeping"
            s.hungry = True
            s.food_status = "none"
            s.max_hp = 90
            s.max_mv = 95
            s.current_room = "Outside Gate [w]"
            s.memory.ensure_room("Outside Gate [w]", ["w"])
            # Bakery is unreachable -> must NOT wake up for hunger
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90, "max_hp": 90, "mv": 15, "max_mv": 95}, []), "Resting -> use 'wait'")
            # Even if bakery IS reachable, mv <= 10 keeps sleeping first
            s.memory.ensure_room("The Bakery [s]", ["s"])
            s.memory.record_move("Outside Gate [w]", "w", "The Bakery [s]")
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90, "max_hp": 90, "mv": 9, "max_mv": 95}, []), "Resting -> use 'wait'")
            # Once mv >= 24 (max(20, 25% of 95)=23) and hp >= 70%, wakes up
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90, "max_hp": 90, "mv": 25, "max_mv": 95}, []), "Needs while resting -> use 'wake'")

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

    def test_unknown_npc_keyword_squirrel_and_chipmunk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.last_raw_output = (
                "Forest Trail\n[ Exits: n s ]\n"
                "\x1b[33mA gray squirrel with a bushy tail is foraging for nuts here.\x1b[0m\n"
            )
            s.last_output = "Forest Trail\n[ Exits: n s ]\nA gray squirrel with a bushy tail is foraging for nuts here.\n"
            self.assertEqual(s._unknown_npc_keyword(), "squirrel")

            s.last_raw_output = (
                "Forest Trail\n[ Exits: n s ]\n"
                "\x1b[33mA small brown-red chipmunk dashes from tree to tree here.\x1b[0m\n"
            )
            s.last_output = "Forest Trail\n[ Exits: n s ]\nA small brown-red chipmunk dashes from tree to tree here.\n"
            self.assertEqual(s._unknown_npc_keyword(), "chipmunk")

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

    def test_advisor_poc_triggers_on_stall_and_builds_context(self) -> None:
        import json
        from unittest import mock
        from mud_lib.advisor import advise_goal_apfel, build_advisor_prompt, should_advise

        self.assertFalse(should_advise(7))
        self.assertTrue(should_advise(8))

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.level = 7
            s.gold = 120
            s.bank_gold = 362
            s.current_room = "A Shaded Path [e,w]"
            s.memory.ensure_room("A Shaded Path [e,w]", ["e", "w"])
            s.memory.ensure_room("The Plains [e,w]", ["e", "w"])
            s.memory.record_move("A Shaded Path [e,w]", "e", "The Plains [e,w]")
            s.memory.record_mob_xp("brown fox", 145, room="A Shaded Path [e,w]")
            s.memory.record_loot_gold("brown fox", 20)

            prompt = build_advisor_prompt(s, "explore Haon-Dor", ["1. w -> A Shaded Path"])
            self.assertIn("TOP_YIELD_MOBS: brown fox (~145xp/20g)", prompt)
            self.assertIn("Bank=362", prompt)

            fake_proc = mock.Mock(
                returncode=0,
                stdout=json.dumps({"goal": "hunt on The Plains", "goto": "The Plains", "reason": "stalled in forest"}),
            )
            with mock.patch("mud_lib.advisor.subprocess.run", return_value=fake_proc):
                new_goal, goto_cmd, reason = advise_goal_apfel(s, "explore Haon-Dor", ["1. w"], apfel_bin="apfel")
            self.assertEqual(new_goal, "hunt on The Plains")
            self.assertEqual(goto_cmd, "goto The Plains")
            self.assertEqual(reason, "stalled in forest")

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

    def test_plains_continues_west_toward_forest_when_healthy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.level = 7
            s.current_room = "A Road Through The Plains | You are on a dust covered east-west  [e,w]"
            s.memory.ensure_room(s.current_room, ["e", "w"])
            s.last_command = "w"  # _goto_target overwrites last_command with step_dir
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 90, "max_hp": 90, "mv": 10}, []),
                "Continue west toward Haon-Dor -> use 'w'",
            )

    def test_satisfied_edge_reqs_and_lock_ttl_expiration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.current_room = "Dock [e,n]"
            s.memory.ensure_room("Dock [e,n]", ["e", "n"])
            s.memory.ensure_room("Island [w]", ["w"])
            s.memory.ensure_room("Castle [s]", ["s"])
            s.memory.record_move("Dock [e,n]", "e", "Island [w]")
            s.memory.record_move("Dock [e,n]", "n", "Castle [s]")
            s.memory.record_edge_meta("Dock [e,n]", "e", requires="boat")
            s.memory.record_edge_meta("Dock [e,n]", "n", locked=True)

            # Without boat: Island blocked; with boat: Island reachable
            s.bag_items = ["a lantern"]
            self.assertEqual(s._satisfied_edge_reqs(), set())
            self.assertIsNone(s.memory.find_path("Dock [e,n]", "Island", satisfied_reqs=s._satisfied_edge_reqs()))
            s.bag_items = ["a small boat"]
            self.assertIn("boat", s._satisfied_edge_reqs())
            self.assertEqual(
                s.memory.find_path("Dock [e,n]", "Island", satisfied_reqs=s._satisfied_edge_reqs()),
                ("Island [w]", ["e"]),
            )

            # Fresh lock blocks Castle; expired lock (>300s) unblocks Castle
            self.assertIsNone(s.memory.find_path("Dock [e,n]", "Castle"))
            s.memory.data["rooms"]["Dock [e,n]"]["edge_meta"]["n"]["last_verified"] = 1.0
            self.assertEqual(s.memory.find_path("Dock [e,n]", "Castle"), ("Castle [s]", ["n"]))

            # Real blocked-step path: failed + typed lock metadata. TTL expiry reopens it.
            s.memory.data["rooms"]["Dock [e,n]"]["edge_meta"]["n"]["last_verified"] = int(time.time())
            s.memory.record_failure("Dock [e,n]", "n")
            self.assertIsNone(s.memory.find_path("Dock [e,n]", "Castle"))
            s.memory.data["rooms"]["Dock [e,n]"]["edge_meta"]["n"]["last_verified"] = 1.0
            self.assertEqual(s.memory.find_path("Dock [e,n]", "Castle"), ("Castle [s]", ["n"]))
            self.assertNotIn("n", s.memory.effective_failed_commands("Dock [e,n]"))

            # Acquiring a required key/boat reopens a previously failed requirement edge.
            s.memory.record_failure("Dock [e,n]", "e")
            self.assertIsNone(s.memory.find_path("Dock [e,n]", "Island"))
            self.assertEqual(
                s.memory.find_path("Dock [e,n]", "Island", satisfied_reqs={"boat"}),
                ("Island [w]", ["e"]),
            )

    def test_recover_hint_enforced_by_guardrail(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You go to sleep.\n90H 100M 3V >",
            ])
            s.current_room = "A Road Through The Plains [e,w]"
            s.memory.ensure_room(s.current_room, ["e", "w"])
            s.last_output = "A Road Through The Plains\n[ Exits: e w ]\n90H 100M 3V >"
            with mock.patch.object(llm_mod, "ask_apfel_cli", side_effect=AssertionError("LLM should not be called")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("guardrail: Low stamina -> use 'recover'", out)
            self.assertEqual(s.client.sent, ["sleep"])

    def test_follow_path_hint_enforced_by_guardrail(self) -> None:
        from unittest import mock
        from mud_lib import llm as llm_mod
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Main Street\n[ Exits: e w ]\n90H 100M 80V >",
            ])
            s.current_room = "Market Square [e,n,s,w]"
            s.memory.ensure_room("Market Square [e,n,s,w]", ["e", "n", "s", "w"])
            s.memory.ensure_room("Main Street [e,w]", ["e", "w"])
            s.memory.ensure_room("Forest Trail [e,w]", ["e", "w"])
            s.memory.record_move("Market Square [e,n,s,w]", "w", "Main Street [e,w]")
            s.memory.record_move("Main Street [e,w]", "w", "Forest Trail [e,w]")
            s.memory.data["rooms"]["Market Square [e,n,s,w]"]["neighbors"].update({"e": "Market Square [e,n,s,w]", "n": "Market Square [e,n,s,w]", "s": "Market Square [e,n,s,w]"})
            s.memory.data["rooms"]["Main Street [e,w]"]["neighbors"]["e"] = "Market Square [e,n,s,w]"
            s.last_output = "Market Square\n[ Exits: e n s w ]\n90H 100M 80V >"
            with mock.patch.object(llm_mod, "ask_apfel_cli", side_effect=AssertionError("LLM should not be called")):
                out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("guardrail: Follow path -> use 'w'", out)
            self.assertEqual(s.client.sent, ["w"])

    def test_obstacle_key_blocks_and_unlocks_door(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The gate seems to be closed.\n90H 100M 80V >",
                "It seems to be locked.\n90H 100M 80V >",
                "It seems to be locked.\n90H 100M 80V >",
                "*Click*\n90H 100M 80V >",
                "Okay.\n90H 100M 80V >",
                "Vault\n   Inside.\n[ Exits: w ]\n90H 100M 79V >",
            ])
            s.current_room = "Hall [e]"
            s.memory.ensure_room("Hall [e]", ["e"])
            s.memory.ensure_room("Vault [w]", ["w"])
            s.memory.record_move("Hall [e]", "e", "Vault [w]")

            # Without a key: closed+locked gate records obstacle='gate', requires='key', locked=True
            s.act("e")
            s.auto_open_door_if_closed("e")
            meta = s.memory.get_edge_meta("Hall [e]", "e")
            self.assertTrue(meta.get("locked"))
            self.assertEqual(meta.get("requires"), "key")
            self.assertEqual(meta.get("obstacle"), "gate")
            self.assertIsNone(s.memory.find_path("Hall [e]", "Vault", satisfied_reqs=s._satisfied_edge_reqs()))

            # Picking up a key reopens BFS path and suggests unlock hint
            s.bag_items = ["a brass key"]
            self.assertEqual(
                s.memory.find_path("Hall [e]", "Vault", satisfied_reqs=s._satisfied_edge_reqs()),
                ("Vault [w]", ["e"]),
            )
            self.assertEqual(
                s._prioritized_hint([], None, {"hp": 90}, []),
                "Key unlocks gate -> use 'unlock gate e'",
            )

            # Expired lock TTL also reopens 'open gate e' so auto_open_door_if_closed retries it
            s.memory.record_failure("Hall [e]", "open gate e")
            s.memory.data["rooms"]["Hall [e]"]["edge_meta"]["e"]["last_verified"] = 1.0
            self.assertNotIn("open gate e", s.memory.effective_failed_commands("Hall [e]"))

            # auto_open_door_if_closed retries unlock -> open -> move when carrying a key
            s.last_output = "The gate seems to be closed.\n90H 100M 80V >"
            s.auto_open_door_if_closed("e")
            self.assertEqual(s.client.sent[-3:], ["unlock gate e", "open gate e", "e"])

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

    def test_ghost_exit_telemetry_counts_invalid_exits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "Alas, you cannot go that way...\n90H 100M 80V >",
                "Room\n   Desc.\n[ Exits: w ]\n90H 100M 79V >",
            ])
            self.assertEqual(s.ghost_exits, 0)
            s.act("e")
            self.assertEqual(s.ghost_exits, 1)
            s.act("w")
            self.assertEqual(s.ghost_exits, 1)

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


if __name__ == "__main__":
    unittest.main()
