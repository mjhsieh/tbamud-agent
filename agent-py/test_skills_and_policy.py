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


class TestSkillsAndPolicy(HarnessTestCase):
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

    def test_light_out_hint_and_recover(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["It is pitch black...", "You hold a torch."])
            s.act("n")
            self.assertTrue(s.light_out)
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Pitch black -> use 'hold torch'")
            s.recover()
            self.assertEqual(s.client.sent, ["n", "hold torch"])
            self.assertFalse(s.light_out)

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

    def test_corpse_line_does_not_trigger_kill_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s.memory.record_consider("newbie monster", "The perfect match!", level=1)
            s.last_output = "A Nexus\n   Intersection.\n[ Exits: n e s w ]\nThe corpse of the newbie monster is lying here."
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

            s.memory.record_consider("thing", "The perfect match!", level=1)
            s.last_output = "The Dark Passageway\n   You can't see anything but the ground.\n[ Exits: n s ]"
            self.assertIsNone(s._prioritized_hint([], None, {}, []))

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

            # 0-gold item rejected by shopkeeper ('that thing is worthless!') triggers sac <kw>
            s_sac = self._make_session(tmp, [
                "Agy You've got to be kidding, that thing is worthless!",
                "You sacrifice a wooden club to the Gods.\nYour sacrifice to the Gods is rewarded with 2 gold coins.",
            ])
            s_sac.act("sell club")
            self.assertIn("club", s_sac.worthless_items)
            self.assertEqual(s_sac._prioritized_hint([], None, {}, []), "Worthless spare gear -> use 'sac club'")
            s_sac.act("sac club")
            self.assertEqual(s_sac.worthless_items, [])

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

            # Unknown dark room (current_room=None) recalls first before restocking at General Store
            s3_dark = self._make_session(tmp, [
                "You don't seem to have a torch.",
                "The Temple Of Midgaard\n   Temple.\n[ Exits: e ]\n95H 100M 90V >",
                "The General Store\n   Store.\n[ Exits: s ]\n95H 100M 90V >",
                "The grocer tells you, 'That'll be 15 coins, please.'\nYou now have a torch.",
                "You light a torch and hold it.",
            ])
            s3_dark.gold = 50
            s3_dark.light_out = True
            s3_dark.need_light_buy = True
            s3_dark.current_room = None
            s3_dark.memory.ensure_room("The Temple Of Midgaard | Temple. [e]", ["e"])
            s3_dark.memory.ensure_room("The General Store [s]", ["s"])
            s3_dark.memory.record_move("The Temple Of Midgaard | Temple. [e]", "e", "The General Store [s]")
            s3_dark.recover()
            self.assertFalse(s3_dark.need_light_buy)
            self.assertIn("recall", s3_dark.client.sent)
            self.assertIn("buy torch", s3_dark.client.sent)

            # If recall fails from unknown room, need_light_buy clears so recover doesn't loop
            s3_stuck = self._make_session(tmp, [
                "You don't seem to have a torch.",
                "You can't recall!",
            ])
            s3_stuck.gold = 50
            s3_stuck.light_out = True
            s3_stuck.need_light_buy = True
            s3_stuck.current_room = None
            s3_stuck.recover()
            self.assertFalse(s3_stuck.need_light_buy)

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

            # Clue seen before combat persists after combat/looting ends and is only read once per room
            from mud_lib.parser import parse_room_clues
            self.assertEqual(
                parse_room_clues("Gate\n[ Exits: n ]\nA bronze plaque is here.\nA notice is tacked to the post.\n"),
                ["plaque", "notice"],
            )
            self.assertEqual(
                parse_room_clues("Inn\n[ Exits: s ]\nA guard watches for the first sign of trouble.\n"),
                [],
            )
            s5 = self._make_session(tmp, [
                "Forest Path\n   Trees surround you.\n[ Exits: n s ]\nA wooden sign nailed to a tree is here, You'd better read it...\nA squirrel is here.",
                "The squirrel is dead! R.I.P.\nYou receive 15 experience points.\n30H 10M 50V >",
                "The corpse of the squirrel seems to be empty.\n30H 10M 50V >",
                "You sacrifice the corpse.\n30H 10M 50V >",
                "Beware of the dragon to the north!\n30H 10M 50V >",
                "Forest Path\n   Trees surround you.\n[ Exits: n s ]\nA wooden sign nailed to a tree is here, You'd better read it...",
            ])
            s5.act("n")
            self.assertEqual(s5.room_clues, ["sign"])
            s5.act("kill squirrel")
            s5.act("get all corpse")
            s5.act("sac corpse")
            self.assertEqual(s5.room_clues, ["sign"])
            self.assertEqual(s5._prioritized_hint(["n"], None, {}, []), "Unread sign -> use 'read sign'")
            s5.act("read sign")
            self.assertEqual(s5.room_clues, [])
            self.assertEqual(s5._prioritized_hint(["n"], None, {}, []), "Explore exit -> use 'n'")
            # Revisiting the same room does not re-read the sign
            s5.act("n")
            self.assertEqual(s5._prioritized_hint(["n"], None, {}, []), "Explore exit -> use 'n'")

            # Boat-gated exit with stale edge_meta stops looping after 'You need a boat to go there.'
            s6 = self._make_session(tmp, [
                "You need a boat to go there.\n90H 100M 95V >",
            ])
            s6.memory.ensure_room("The Levee", ["n", "s"])
            s6.memory.ensure_room("On The River", ["e", "n", "w"])
            s6.memory.record_move("The Levee", "s", "On The River")
            s6.memory.data["rooms"]["The Levee"]["edge_meta"]["s"]["last_verified"] = 1
            s6.current_room = "The Levee"
            s6.act("s")
            meta_s = s6.memory.get_edge_meta("The Levee", "s")
            self.assertEqual(meta_s.get("requires"), "boat")
            self.assertGreater(meta_s.get("last_verified", 0), 1)
            self.assertIsNone(s6.memory.next_step_to_unexplored("The Levee", satisfied_reqs=s6._satisfied_edge_reqs()))
            s6.bag_items = ["a wooden boat"]
            self.assertIsNotNone(s6.memory.find_path("The Levee", "On The River", satisfied_reqs=s6._satisfied_edge_reqs()))

            # Invalid 'look sailor inventory' and repeated 'look/talk sailor' fall back to hint_cmd
            from mud_lib.policy import apply_post_llm_guards
            s6._looked_npcs.add("sailor")
            self.assertEqual(
                apply_post_llm_guards(s6, "look sailor inventory", "check", "", "n")[0],
                "n",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "look sailor", "check", "", "n")[0],
                "n",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "talk sailor", "talk", "", "n")[0],
                "n",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "clean corpse", "cleanup", "", "sac corpse")[0],
                "sac corpse",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "kill thing", "crawler", "", "kill thing")[0],
                "kill thing",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "get all gold", "loot", "", "wait")[0],
                "wait",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "get gold coins", "loot", "", "n")[0],
                "n",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "get all mace", "loot", "", "get coins")[0],
                "get coins",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "kick who?", "echo", "", "wait")[0],
                "wait",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "combat round -> use 'wait'", "echo", "", "wait")[0],
                "wait",
            )
            self.assertEqual(
                apply_post_llm_guards(s6, "leave room", "echo", "", "w")[0],
                "w",
            )
            # 'You see a pawn standing here...' extracts 'pawn', not 'standing'
            from mud_lib.policy import unknown_npc_keyword
            s6.last_raw_output = ""
            s6.last_output = "A White Square\n   Marble.\n[ Exits: n e s w ]\nYou see a pawn standing here waiting for orders.\n"
            self.assertEqual(unknown_npc_keyword(s6), "pawn")
            # Chessboard zone card triggers high-level back-out for L7
            s6.level = 7
            s6.last_move_dir = "e"
            s6.current_room = "A White Square | You are standing on a white marble s [d,e,n,w]"
            s6.last_output = "A White Square\n[ Exits: d e n w ]\n90H 100M 90V >"
            self.assertEqual(
                s6._prioritized_hint([], None, {}, []),
                "Zone Chessboard (12-20) too high for L7 -> back out via 'w'",
            )
            # Stepping into a too-high zone records the entry edge failed on prev_room so BFS won't re-enter
            s_cb = self._make_session(tmp, [
                "The Great Chessboard Of Midgaard\n   Gate.\n[ Exits: e w ]\n90H 100M 71V >",
            ])
            s_cb.level = 7
            s_cb.memory.ensure_room("The Dirt Path [e,w]", ["e", "w"])
            s_cb.memory.ensure_room("The Great Chessboard Of Midgaard [e,w]", ["e", "w"])
            s_cb.memory.ensure_room("Inside Chessboard [e]", ["e"])
            s_cb.memory.record_move("The Dirt Path [e,w]", "w", "The Great Chessboard Of Midgaard [e,w]")
            s_cb.memory.record_move("The Great Chessboard Of Midgaard [e,w]", "w", "Inside Chessboard [e]")
            s_cb.current_room = "The Dirt Path [e,w]"
            s_cb.act("w")
            self.assertIn("w", s_cb.memory.effective_failed_commands("The Dirt Path [e,w]", satisfied_reqs=s_cb._satisfied_edge_reqs()))
            self.assertIsNone(s_cb.memory.next_step_to_unexplored("The Dirt Path [e,w]", satisfied_reqs=s_cb._satisfied_edge_reqs()))
            # Backing out ('e') clears failed list via reverse record_move, but level_12 edge_meta keeps it blocked until L12
            s_cb.memory.record_move("The Dirt Path [e,w]", "w", "The Great Chessboard Of Midgaard [e,w]")
            self.assertIsNone(s_cb.memory.next_step_to_unexplored("The Dirt Path [e,w]", satisfied_reqs=s_cb._satisfied_edge_reqs()))
            s_cb.level = 12
            self.assertIsNotNone(s_cb.memory.next_step_to_unexplored("The Dirt Path [e,w]", satisfied_reqs=s_cb._satisfied_edge_reqs()))
            # consider thing -> look thing (returns 'creepy crawler' alias) preserves _just_considered_safe -> kill thing
            s_lk = self._make_session(tmp, [
                "The perfect match!\n",
                "Yuck! Disgusting bug.\nThe creepy crawler is in excellent condition.\n",
            ])
            s_lk.act("consider thing")
            self.assertEqual(s_lk._prioritized_hint(["s"], None, {}, []), "Inspect NPC -> use 'look thing'")
            s_lk.act("look thing")
            self.assertEqual(s_lk._prioritized_hint(["s"], None, {}, []), "Safe XP target -> use 'kill thing'")
            # Server 'above your recommended level' warning triggers back-out even without zone card
            s6.level = 1
            s6.last_move_dir = "e"
            s6.current_room = "The City Entrance [e,w]"
            s6.last_output = "This zone is above your recommended level.\nThe City Entrance\n[ Exits: e w ]\n20H 100M 74V >"
            self.assertEqual(
                s6._prioritized_hint([], None, {}, []),
                "Current zone too high for L1 -> back out via 'w'",
            )
            # Deep inside a high-level zone with a mapped path to Temple Square -> goto instead of w<->e ping-pong
            s6.memory.ensure_room("The Temple Square", ["e"])
            s6.memory.record_move("The City Entrance [e,w]", "e", "The Temple Square")
            self.assertEqual(
                s6._prioritized_hint([], None, {}, []),
                "Current zone too high for L1 -> use 'goto The Temple Square'",
            )
            # 'A horse does horsely things here.' extracts 'horse', not 'things'
            s6.last_output = "The Corral\n[ Exits: n ]\nA horse does horsely things here.\n"
            self.assertEqual(unknown_npc_keyword(s6), "horse")
            s6.last_output = "The newbie monster is dead! R.I.P.\nYou receive 133 experience points.\n"
            self.assertEqual(
                apply_post_llm_guards(s6, "kick", "finish", "", "get all corpse")[0],
                "get all corpse",
            )
            s6.last_output = ""
            # Dark room backout: guard_invalid_move skips when light_out=True and Dark & is a guardrail
            from mud_lib.policy import guard_invalid_move, resolve_guardrail_command
            s6.memory.ensure_room("Parent [n]", ["n"])
            s6.current_room = "Parent [n]"
            s6.light_out = True
            self.assertIsNone(guard_invalid_move(s6, "s", "s"))
            self.assertEqual(
                resolve_guardrail_command(s6, "Dark & no torch -> back out via 's'", "s"),
                ("s", "(guardrail: Dark & no torch -> back out via 's')"),
            )
            s6.light_out = False
            s6.room_items = ["A handful of gold coins is lying here."]
            self.assertEqual(s6._prioritized_hint(["n"], None, {}, []), "Gold on ground -> use 'get coins'")
            s6.room_items = []
            from mud_lib.policy import resolve_guardrail_command
            self.assertEqual(
                resolve_guardrail_command(s6, "Clean up empty corpse -> use 'sac corpse'", "sac corpse"),
                ("sac corpse", "(guardrail: Clean up empty corpse -> use 'sac corpse')"),
            )

            # Leave room -> prefers least-recently-visited neighbor to break 3-room cycles
            s6.memory.ensure_room("Alley", ["e", "w"])
            s6.memory.ensure_room("EastEnd", ["w"])
            s6.memory.ensure_room("WestPlaza", ["e"])
            s6.memory.record_move("Alley", "e", "EastEnd")
            s6.memory.record_move("Alley", "w", "WestPlaza")
            s6.current_room = "Alley"
            s6.last_move_dir = "w"  # came from WestPlaza? No, suppose rev is 'e' vs recent 'EastEnd'
            s6.last_move_dir = "n"
            s6.recent_rooms = ["WestPlaza", "Alley", "EastEnd", "Alley"]
            self.assertEqual(s6._prioritized_hint([], None, {}, []), "Leave room -> use 'w'")
            s6.recent_rooms = ["EastEnd", "Alley", "WestPlaza", "Alley"]
            self.assertEqual(s6._prioritized_hint([], None, {}, []), "Leave room -> use 'e'")
            # Session visit counts break 10-room rings that exceed recent_rooms history
            s6.memory.ensure_room("SideBranch", ["s"])
            s6.memory.ensure_room("Alley", ["e", "n", "w"])
            s6.memory.record_move("Alley", "n", "SideBranch")
            s6.recent_rooms = ["EastEnd", "WestPlaza"]
            s6.room_visit_counts = {"EastEnd": 2, "WestPlaza": 2}
            self.assertEqual(s6._prioritized_hint([], None, {}, []), "Leave room -> use 'n'")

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
                "auto_toggle",
                "teleporter_pickup",
                "corpse_loot",
                "corpse_sac",
                "guildmaster_practice",
                "post_death_recovery",
                "banking_and_upgrade",
                "inventory_cleanup",
                "needs_recovery",
                "east_gate_closed",
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            # Post-death / almost-empty inventory + eq rebuilds teleporter -> bank -> weapon
            s_pd = self._make_session(tmp, [
                "You are using:\nNothing.",
                "You are carrying:\na danish pastry\n",
                "Your current balance is 120 coins.",
                "You withdraw 100 coins.",
                "You now have a dagger.",
                "You wield a dagger.",
            ])
            s_pd.memory.ensure_room("The Great Field Of Midgaard", ["s"])
            s_pd.memory.ensure_room("The Temple Of Midgaard", ["n", "s", "w"])
            s_pd.memory.ensure_room("The Reading Room", ["e"])
            s_pd.memory.ensure_room("The Weapon Shop", ["n"])
            s_pd.memory.record_move("The Great Field Of Midgaard", "s", "The Temple Of Midgaard")
            s_pd.memory.record_move("The Temple Of Midgaard", "w", "The Reading Room")
            s_pd.memory.record_move("The Reading Room", "e", "The Temple Of Midgaard")
            s_pd.memory.record_move("The Temple Of Midgaard", "s", "The Weapon Shop")
            s_pd.current_room = "The Great Field Of Midgaard"
            s_pd.act("equipment")
            s_pd.act("inventory")
            self.assertTrue(s_pd.needs_post_death_recovery())
            ctx_field = SkillContext(lower="grass", in_combat=False, stats={}, failed=[])
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_field),
                "Post-death rebuild: check teleporter -> use 'goto The Reading Room'",
            )
            s_pd.current_room = "The Temple Of Midgaard"
            s_pd.has_teleporter = True
            s_pd._post_death_teleporter_checked = True
            self.assertTrue(s_pd.needs_post_death_recovery())
            ctx_atm = SkillContext(lower="an automatic teller machine is here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_atm),
                "Post-death rebuild: check bank -> use 'balance'",
            )
            s_pd.act("balance")
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_atm),
                "Low pocket gold (0g) -> use 'withdraw 100'",
            )
            s_pd.act("withdraw 100")
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_atm),
                "Post-death rebuild: buy weapon -> use 'goto The Weapon Shop'",
            )
            s_pd.current_room = "The Weapon Shop"
            ctx_shop = SkillContext(lower="the weaponsmith stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_shop),
                "Post-death rebuild: buy starter weapon -> use 'buy dagger'",
            )
            s_pd.act("buy dagger")
            self.assertIn("a dagger", [b.lower() for b in s_pd.bag_items])
            self.assertEqual(
                DEFAULT_SKILLS.first_hint(s_pd, ctx_shop),
                "Equip starter weapon -> use 'wield dagger'",
            )
            s_pd.act("wield dagger")
            self.assertFalse(s_pd.needs_post_death_recovery())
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
            s = self._make_session(tmp, [
                "You get a bright green newbie vest from the corpse of the newbie monster.\nThe corpse of the newbie monster seems to be empty.\n",
                "You wear a bright green newbie vest.\n",
                "Name: a warhammer\nType: WEAPON\nWeight: 5, Cost to Sell: 20, Cost to Buy: 100\nCan be worn on: TAKE WIELD\nDamage Dice is '1D6' for an average per-round damage of 3.5.\n",
                "Name: a long sword\nType: WEAPON\nWeight: 8, Cost to Sell: 100, Cost to Buy: 791\nCan be worn on: TAKE WIELD\nDamage Dice is '1D8' for an average per-round damage of 4.5.\n",
            ])
            # Non-coin corpse loot triggers wear all once
            s.act("get all corpse")
            self.assertTrue(s.loot_equip_pending)
            ctx = SkillContext(lower="the weaponsmith stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Looted gear -> use 'wear all'")
            s.act("wear all")
            self.assertFalse(s.loot_equip_pending)

            s.bag_full = False
            s.has_long_sword = True
            s.has_wielded_weapon = True
            s.eq_items = ["<wielded>             a long sword"]
            s.bag_items = ["a glowing lantern", "a warhammer"]
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Compare gear at shop -> use 'identify warhammer'")
            s.act("identify warhammer")
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Compare worn weapon -> use 'identify sword'")
            s.act("identify sword")
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Extra weapon at shop -> use 'sell warhammer'")
            # Stronger weapon in bag triggers remove of weaker wielded weapon (stripping '..It has ...' aura suffix)
            s.eq_items = ["<wielded>             a shiny newbie dagger ..It has a soft glowing aura!"]
            s.identified_items["warhammer"]["avg_dmg"] = 7.0
            s.identified_items["dagger"] = {"avg_dmg": 2.5}
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Stronger weapon (7.0>2.5) -> use 'remove dagger'")
            # Naked eq + armor in bag at login triggers wear all once
            s.eq_checked = True
            s.eq_items = ["<used as light> a torch", "<wielded> a shiny newbie dagger"]
            s.bag_items = ["a bright green newbie vest"]
            s._wear_all_checked = False
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Wear carried gear -> use 'wear all'")
            s.act("wear all")
            self.assertTrue(s._wear_all_checked)
            # Weaponsmith ignores armor items (no identify vest loop)
            s.bag_items = ["a bright green newbie vest"]
            self.assertIsNone(InventoryCleanupSkill().hint(s, ctx))
            # Unwielded character with many items in bag still gets 'wield dagger'
            s.has_wielded_weapon = False
            s.eq_items = ["<used as light> a torch", "<worn on body> a vest", "<worn on neck> a collar"]
            s.bag_items = ["a danish", "a canteen", "a dagger", "a second dagger"]
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "No wielded weapon -> use 'wield dagger'")
            # AutoToggleSkill checks toggle once and enables AutoLoot/AutoGold/AutoSac
            from mud_lib.skills import AutoToggleSkill
            s_auto = self._make_session(tmp, [
                "AutoLoot: OFF  AutoGold: OFF  AutoSac: OFF\n",
                "Autoloot enabled.\n",
                "Autogold enabled.\n",
                "Autosac enabled.\n",
                "The newbie monster is dead! R.I.P.\nYou get a bright green newbie vest from the corpse of the newbie monster.\n",
            ])
            s_auto._toggles_pending = True
            s_auto.toggles_checked = False
            self.assertEqual(AutoToggleSkill().hint(s_auto, ctx), "Check auto-toggles -> use 'toggle'")
            s_auto.act("toggle")
            self.assertEqual(AutoToggleSkill().hint(s_auto, ctx), "Enable AutoLoot -> use 'autoloot'")
            s_auto.act("autoloot")
            self.assertEqual(AutoToggleSkill().hint(s_auto, ctx), "Enable AutoGold -> use 'autogold'")
            s_auto.act("autogold")
            self.assertEqual(AutoToggleSkill().hint(s_auto, ctx), "Enable AutoSac -> use 'autosac'")
            s_auto.act("autosac")
            self.assertIsNone(AutoToggleSkill().hint(s_auto, ctx))
            self.assertTrue(s_auto.auto_loot)
            self.assertTrue(s_auto.auto_gold)
            self.assertTrue(s_auto.auto_sac)
            s_auto.act("wait")
            self.assertEqual(s_auto.unlooted_corpses, 0)
            self.assertEqual(s_auto.empty_corpses, 0)
            self.assertTrue(s_auto.loot_equip_pending)

            # Guard intervention rate excludes guardrail/hint-only bypasses from LLM denominator
            from mud_lib.session_logging import compute_guard_intervention_stats
            stats = compute_guard_intervention_stats([
                {"thought": "(guardrail: Follow path -> use 'n')"},
                {"thought": "(hint-only: Solve thirst -> use 'recover')"},
                {"thought": "(blocked invalid cmd: clean corpse; bad)"},
                {"thought": "(translated natural cmd: talk baker; check)"},
                {"thought": "Explore north exit."},
                {"thought": "Kill safe mob."},
            ])
            self.assertEqual(stats["llm_turns"], 4)
            self.assertEqual(stats["blocked_turns"], 1)
            self.assertEqual(stats["translated_turns"], 1)
            self.assertEqual(stats["guard_intervention_rate"], 50.0)

            # Static curated EXAMPLES: syntax block is off by default and compact when enabled
            from mud_lib.policy import build_apfel_prompt
            s.current_room = "A Nexus"
            s.last_output = "A Nexus\n[ Exits: n s ]\n80H 100M 80V >"
            p_off = build_apfel_prompt(s, "hunt", [], sanitize=True, use_examples=False)
            p_on = build_apfel_prompt(s, "hunt", [], sanitize=True, use_examples=True)
            self.assertNotIn("EXAMPLES:", p_off)
            self.assertIn("EXAMPLES:", p_on)
            self.assertIn("sac corpse", p_on)
            self.assertLess(len(p_on) - len(p_off), 180)

            # Dynamic FewShotIndex excludes guardrail/blocked/failed turns and retrieves deterministically
            from mud_lib.fewshot import FewShotIndex
            idx = FewShotIndex.from_rows([
                {"room": "A Nexus [n,s]", "room_after": "A Bright Hallway [n,s]", "cmd": "n", "thought": "(guardrail: Follow path -> use 'n')", "output": "A Bright Hallway", "hint": "Follow path -> use 'n'"},
                {"room": "A Nexus [n,s]", "room_after": "A Nexus [n,s]", "cmd": "clean corpse", "thought": "(blocked invalid cmd: clean corpse)", "output": "Huh!?!", "hint": "Clean up empty corpse -> use 'sac corpse'"},
                {"room": "A Nexus [n,s]", "room_after": "A Nexus [n,s]", "cmd": "sac corpse", "thought": "Sacrifice empty corpse for XP.", "output": "You sacrifice the corpse of the crawler to the Gods.", "hint": "Clean up empty corpse -> use 'sac corpse'"},
                {"room": "A Nexus [n,s]", "room_after": "A Bright Hallway [n,s]", "cmd": "n", "thought": "Explore north passage.", "output": "A Bright Hallway\n[ Exits: n s ]", "hint": "Explore exit -> use 'n'"},
            ])
            self.assertEqual(len(idx.entries), 2)
            hits = idx.retrieve("A Nexus [n,s]", "Clean up empty corpse -> use 'sac corpse'", False, "The corpse is empty.", limit=2)
            self.assertEqual(hits[0], "a nexus (sac) -> sac corpse")
            p_dyn = build_apfel_prompt(s, "hunt", [], sanitize=True, use_examples=True, fewshot_index=idx)
            self.assertIn("EXAMPLES: a nexus", p_dyn)

            # Trimmed ontology LESSONS: renders blocked edge reasons and room deaths only when present
            self.assertNotIn("LESSONS:", build_apfel_prompt(s, "hunt", []))
            s.memory.ensure_room("The Levee", ["n", "s"])
            s.memory.record_edge_meta("The Levee", "s", requires="boat")
            s.memory.data.setdefault("deaths", []).append({"room": "The Levee", "killer_hint": "A pirate slashes you!"})
            s.current_room = "The Levee"
            s.last_output = "The Levee\n[ Exits: n s ]\n90H 100M 90V >"
            p_less = build_apfel_prompt(s, "hunt", [], sanitize=True)
            self.assertIn("LESSONS: s needs boat; prior death here", p_less)
            s.bag_items = ["a wooden boat"]
            p_boat = build_apfel_prompt(s, "hunt", [], sanitize=True)
            self.assertNotIn("s needs boat", p_boat)

            # Pre-flight API check fails fast with clear Ollama / --apfel-cli hint when unreachable
            from mud_agent import check_api_reachable
            import unittest.mock as _mock
            with _mock.patch("mud_agent.socket.create_connection", side_effect=ConnectionRefusedError("refused")):
                with self.assertRaises(SystemExit) as cm:
                    check_api_reachable("http://127.0.0.1:11434/api/chat")
                self.assertIn("Start Ollama (ollama serve) or pass --apfel-cli", str(cm.exception))

            # rich_context=True surfaces EQ:, BAG:, and wider RECENT: without changing apfel compact mode
            s.eq_items = ["<wielded> a long sword"]
            s.bag_items = ["a danish pastry", "a brass lantern"]
            rec = [f"cmd{i} -> ok" for i in range(5)]
            p_compact = build_apfel_prompt(s, "hunt", rec, rich_context=False)
            p_rich = build_apfel_prompt(s, "hunt", rec, rich_context=True)
            self.assertNotIn("EQ:", p_compact)
            self.assertNotIn("cmd0 -> ok", p_compact)
            self.assertIn("EQ: <wielded> a long sword", p_rich)
            self.assertIn("BAG: a danish pastry, a brass lantern", p_rich)
            self.assertIn("cmd0 -> ok", p_rich)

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
            s.memory.data["deaths"] = [{"room": "The Plains [e,w]", "killer_hint": "You are DEAD! R.I.P. massive minotaur"}]

            prompt = build_advisor_prompt(s, "explore Haon-Dor", ["1. w -> A Shaded Path"])
            self.assertIn("TOP_YIELD_MOBS: brown fox (~145xp/20g)", prompt)
            self.assertIn("Bank=362", prompt)
            self.assertNotIn("dead!", prompt.lower())
            self.assertNotIn("r.i.p.", prompt.lower())

            fake_proc = mock.Mock(
                returncode=0,
                stdout=json.dumps({"goal": "hunt on The Plains", "goto": "The Plains", "reason": "stalled in forest"}),
            )
            with mock.patch("mud_lib.advisor.subprocess.run", return_value=fake_proc):
                new_goal, goto_cmd, reason = advise_goal_apfel(s, "explore Haon-Dor", ["1. w"], apfel_bin="apfel")
            self.assertEqual(new_goal, "hunt on The Plains")
            self.assertEqual(goto_cmd, "goto The Plains")
            self.assertEqual(reason, "stalled in forest")

            # Locked edge requires key -> goto is suppressed without key and allowed once key is held
            s.memory.data["rooms"]["A Shaded Path [e,w]"]["edge_meta"] = {
                "e": {"locked": True, "requires": "key", "obstacle": "gate"}
            }
            with mock.patch("mud_lib.advisor.subprocess.run", return_value=fake_proc):
                _, locked_goto, _ = advise_goal_apfel(s, "explore Haon-Dor", ["1. w"], apfel_bin="apfel")
            self.assertIsNone(locked_goto)
            s.bag_items.append("a brass key")
            with mock.patch("mud_lib.advisor.subprocess.run", return_value=fake_proc):
                _, unlocked_goto, _ = advise_goal_apfel(s, "explore Haon-Dor", ["1. w"], apfel_bin="apfel")
            self.assertEqual(unlocked_goto, "goto The Plains")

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


if __name__ == "__main__":
    unittest.main()
