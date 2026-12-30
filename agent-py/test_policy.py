#!/usr/bin/env python3
"""Unit and replay tests for policy, hints, guardrails, prompts, and navigation."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from test_support import HarnessTestCase  # noqa: E402


class TestPolicy(HarnessTestCase):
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

    def test_no_exits_recall_and_stunned_zero_hp_guardrail(self) -> None:
        from mud_lib.policy import resolve_guardrail_command

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.has_teleporter = True
            s.current_room = "Mid-Air"
            s.memory.ensure_room("Mid-Air", [])
            s.last_output = "Mid-Air\n[ Exits: None!]\n1H 100M 75V >"
            hint_recall = s._prioritized_hint([], None, {"hp": 1}, [])
            self.assertEqual(hint_recall, "No exits -> use 'recall'")
            self.assertEqual(resolve_guardrail_command(s, hint_recall, "recall"), ("recall", f"(guardrail: {hint_recall})"))

            s.last_output = "0H 100M 75V >"
            hint_stun = s._prioritized_hint([], None, {"hp": 0}, [])
            self.assertEqual(hint_stun, "Stunned (0 HP) -> use 'wait'")
            self.assertEqual(resolve_guardrail_command(s, hint_stun, "wait"), ("wait", f"(guardrail: {hint_stun})"))

    def test_guard_invalid_command_rejects_unparsed_nouns_and_prose(self) -> None:
        from mud_lib.guards import guard_invalid_command

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            self.assertEqual(guard_invalid_command(s, "candle", fallback_hint_cmd="n"), "n")
            self.assertEqual(guard_invalid_command(s, "maggot", fallback_hint_cmd="look maggot"), "look maggot")
            self.assertEqual(
                guard_invalid_command(s, "You slash the sewer rat hard.", fallback_hint_cmd="wait"),
                "wait",
            )
            self.assertIsNone(guard_invalid_command(s, "look", fallback_hint_cmd="n"))
            self.assertIsNone(guard_invalid_command(s, "w", fallback_hint_cmd="n"))

    def test_safe_xp_target_skips_just_killed_mob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.level = 5
            s.memory.ensure_room("A Junction [n,e,w]", ["n", "e", "w"])
            s.current_room = "A Junction [n,e,w]"
            s.memory.record_consider("maggot", "Easy.", level=5)
            s.memory.record_mob_role("maggot", "monster")
            s.last_output = (
                "The maggot cries out in agony as you slash its ribcage open!\n"
                "The maggot is dead!  R.I.P.\n"
                "You receive 301 experience points.\n"
                "86H 100M 91V >"
            )
            hint = s._prioritized_hint(["w"], None, {"hp": 86, "mv": 91}, [])
            self.assertNotEqual(hint, "Safe XP target -> use 'kill maggot'")

    def test_hyphenated_npc_keyword_and_failed_command_guard(self) -> None:
        from mud_lib.guards import guard_failed_command
        from mud_lib.policy import unknown_npc_keyword

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [])
            s.current_room = "The Burnt Room [s,w]"
            s.memory.ensure_room(s.current_room, ["s", "w"])
            s.last_output = (
                "The Burnt Room\n"
                "[ Exits: s w ]\n"
                "The chr-eff'n are crawling here, looking around with its yellow eyes.\n"
                "97H 100M 19V >"
            )
            s.last_raw_output = (
                "The Burnt Room\n"
                "[ Exits: s w ]\n"
                "\x1b[33mThe chr-eff'n are crawling here, looking around with its yellow eyes.\x1b[0m\n"
                "97H 100M 19V >"
            )
            self.assertEqual(unknown_npc_keyword(s), "chr-eff'n")

            s.memory.record_failure(s.current_room, "consider eff")
            self.assertEqual(guard_failed_command(s, "consider eff", fallback_hint_cmd="w"), "w")
            self.assertIsNone(guard_failed_command(s, "w", fallback_hint_cmd="w"))

if __name__ == "__main__":
    unittest.main()
