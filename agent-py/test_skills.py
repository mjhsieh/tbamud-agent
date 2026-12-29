#!/usr/bin/env python3
"""Unit and replay tests for skills, recovery, banking, and shop/inventory flows."""

from __future__ import annotations

import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib import parse_score_stats  # noqa: E402
from test_support import HarnessTestCase  # noqa: E402


class TestSkills(HarnessTestCase):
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
            self.assertEqual(s.bag_items, ["a canteen"])

            # Re-triggering bag_full clears stale bag_items so it runs inventory fresh
            s.bag_items = ["a nonexistent dagger"]
            s.act("get club")
            self.assertTrue(s.bag_full)
            self.assertEqual(s.bag_items, [])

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
                "The weaponsmith tells you, 'I'll give you 20 gold coins for that!'\n",
                "You recite a scroll of identify which dissolves.\nObject 'warhammer'\nType: WEAPON\nCan be worn on: TAKE WIELD\nDamage Dice is '1D6' for an average per-round damage of 3.5.\n",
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
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Appraise gear at shop -> use 'value warhammer'")
            s.act("value warhammer")
            self.assertEqual(s.item_values["warhammer"], 20)
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Extra weapon at shop -> use 'sell warhammer'")
            # Carrying a scroll of identify uses recite scroll <kw> for exact stats
            s.bag_items = ["a scroll of identify", "a warhammer"]
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Identify carried gear -> use 'recite scroll warhammer'")
            s.act("recite scroll warhammer")
            self.assertEqual(s.identified_items["warhammer"]["avg_dmg"], 3.5)
            s.bag_items = ["a glowing lantern", "a warhammer"]
            # Stronger weapon in bag triggers remove of weaker wielded weapon (stripping '..It has ...' aura suffix)
            s.eq_items = ["<wielded>             a shiny newbie dagger ..It has a soft glowing aura!"]
            s.identified_items["warhammer"]["avg_dmg"] = 7.0
            s.identified_items["dagger"] = {"avg_dmg": 2.5}
            self.assertEqual(InventoryCleanupSkill().hint(s, ctx), "Stronger weapon (7.0>2.5) -> use 'remove dagger'")

            # Stronger armor in bag removes weaker worn armor and equips stronger one without ping-pong
            from mud_lib.policy import resolve_guardrail_command
            s_arm = self._make_session(tmp, [
                "You are using:\n<worn on head>       a leather cap\n<used as light>      a torch (lit)\n<wielded>            a dagger\n90H 100M 90V >",
                "You stop using a leather cap.\n90H 100M 90V >",
                "You wear an iron helm on your head.\n90H 100M 90V >",
            ])
            s_arm.act("eq")
            s_arm.bag_items = ["an iron helm"]
            s_arm.identified_items = {
                "cap": {"type": "ARMOR", "wear": "TAKE HEAD", "ac_apply": 1},
                "helm": {"type": "ARMOR", "wear": "TAKE HEAD", "ac_apply": 4},
            }
            ctx_arm = SkillContext(lower="the armorer stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(InventoryCleanupSkill().hint(s_arm, ctx_arm), "Stronger armor (4>1) -> use 'remove cap'")
            s_arm.act("remove cap")
            self.assertIn("a leather cap", s_arm.bag_items)
            hint_wear = InventoryCleanupSkill().hint(s_arm, ctx_arm)
            self.assertEqual(hint_wear, "Equip better armor -> use 'wear helm'")
            self.assertEqual(resolve_guardrail_command(s_arm, hint_wear, "wear helm"), ("wear helm", f"(guardrail: {hint_wear})"))
            s_arm.act("wear helm")
            self.assertEqual(s_arm.eq_slots["worn on head"]["kw"], "helm")
            self.assertNotIn("an iron helm", s_arm.bag_items)
            # Now cap (AC 1) is weaker than worn helm (AC 4), so it only sells at shop (never removes helm)
            self.assertEqual(InventoryCleanupSkill().hint(s_arm, ctx_arm), "Extra gear at shop -> use 'sell cap'")

            # Spare lantern/torch hot-swap proactively and on burned-out light
            from mud_lib.skills import LightManagementSkill
            s_light = self._make_session(tmp, [
                "You are using:\n<wielded>            a dagger\n90H 100M 90V >",
            ])
            s_light.act("eq")
            s_light.bag_items = ["a brass lantern"]
            ctx_plain = SkillContext(lower="a bright hallway", in_combat=False, stats={}, failed=[])
            self.assertEqual(LightManagementSkill().hint(s_light, ctx_plain), "Spare light in bag -> use 'hold lantern'")

            s_light.eq_slots["used as light"] = {"item": "a lantern", "kw": "lantern", "raw": "<used as light> a lantern"}
            s_light.bag_items = ["a torch"]
            s_light.need_light_swap = True
            self.assertEqual(LightManagementSkill().hint(s_light, ctx_plain), "Light burned out -> use 'remove lantern'")
            s_light.last_command = "remove lantern"
            self.assertEqual(LightManagementSkill().hint(s_light, ctx_plain), "Light burned out -> use 'hold torch'")

            # Permanent light ('jar') upgrades finite 'candle' in <used as light>
            s_light.need_light_swap = False
            s_light.eq_slots["used as light"] = {"item": "a candle", "kw": "candle", "raw": "<used as light> a candle"}
            s_light.bag_items = ["a candle", "a brightly glowing jar"]
            self.assertEqual(LightManagementSkill().hint(s_light, ctx_plain), "Permanent light in bag -> use 'remove candle'")
            del s_light.eq_slots["used as light"]
            self.assertEqual(LightManagementSkill().hint(s_light, ctx_plain), "Spare light in bag -> use 'hold jar'")

            # 0-gold value -> drop -> sac cleanup at shop
            s_zero = self._make_session(tmp, [
                "The weaponsmith tells you, 'I'll give you 0 gold coins for that!'\n90H 100M 90V >",
                "You drop a shiny newbie dagger.\n90H 100M 90V >",
                "Your sacrifice to the Gods is rewarded with 1 gold coins\n90H 100M 90V >",
            ])
            s_zero.bag_items = ["a shiny newbie dagger"]
            ctx_wep = SkillContext(lower="the weaponsmith stands here.", in_combat=False, stats={}, failed=[])
            self.assertEqual(InventoryCleanupSkill().hint(s_zero, ctx_wep), "Appraise gear at shop -> use 'value dagger'")
            s_zero.act("value dagger")
            self.assertEqual(s_zero.item_values["dagger"], 0)
            self.assertEqual(InventoryCleanupSkill().hint(s_zero, ctx_wep), "Worthless gear (0g) -> use 'drop dagger'")
            s_zero.act("drop dagger")
            self.assertIn("dagger", s_zero.worthless_items)
            self.assertEqual(InventoryCleanupSkill().hint(s_zero, ctx_wep), "Worthless spare gear -> use 'sac dagger'")
            s_zero.act("sac dagger")
            self.assertNotIn("dagger", s_zero.worthless_items)
            self.assertEqual(s_zero.bag_items, [])

            # Proactive shop-trim routing when >= 4 non-protected spare gear items accumulate
            s_trim = self._make_session(tmp, [])
            s_trim.has_wielded_weapon = True
            s_trim.eq_checked = True
            s_trim.eq_items = ["<used as light> a jar", "<worn on body> a plate", "<wielded> a long sword"]
            s_trim.memory.ensure_room("The Armory", ["n"])
            s_trim.memory.ensure_room("The Weapon Shop", ["s"])
            s_trim.memory.record_move(s_trim.current_room, "s", "The Armory")
            s_trim.memory.record_move(s_trim.current_room, "e", "The Weapon Shop")
            s_trim.bag_items = ["a leather cap", "a vest", "a pair of boots", "a shiny newbie dagger"]
            self.assertEqual(InventoryCleanupSkill().hint(s_trim, ctx_plain), "Trim inventory -> use 'goto The Armory'")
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

    def test_autoloot_meat_and_autosac_skip_wear_and_get_corpse(self) -> None:
        from mud_lib.skills import CorpseAndPracticeSkill, InventoryCleanupSkill, SkillContext

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The rabbit is dead!  R.I.P.\n"
                "You get a tiny pile of gold coins from the corpse of the rabbit.\n"
                "You get a piece of rabbit meat from the corpse of the rabbit.\n"
                "You sacrifice the corpse of the rabbit to the Gods.\n"
                "87H 100M 76V >",
            ])
            s.auto_loot = True
            s.auto_sac = True
            s.act("wait")
            self.assertFalse(s.loot_equip_pending)
            self.assertEqual(s.unlooted_corpses, 0)
            self.assertTrue(s.corpse_loot_done)
            self.assertTrue(s.corpse_sac_done)
            ctx = SkillContext(lower=s.last_output.lower(), in_combat=False, stats={}, failed=[])
            self.assertIsNone(CorpseAndPracticeSkill().hint(s, ctx))
            self.assertIsNone(InventoryCleanupSkill().hint(s, ctx))

    def test_autosacrifice_enabled_clears_auto_toggle_hint(self) -> None:
        from mud_lib.skills import AutoToggleSkill, SkillContext

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "AutoLoot: ON   AutoGold: ON   AutoSac: OFF\n90H 100M 25V >",
                "Autosacrifice enabled.\n90H 100M 25V >",
            ])
            s._toggles_pending = True
            s.act("toggle")
            self.assertFalse(s.auto_sac)
            ctx = SkillContext(lower=s.last_output.lower(), in_combat=False, stats={}, failed=[])
            self.assertEqual(AutoToggleSkill().hint(s, ctx), "Enable AutoSac -> use 'autosac'")

            s.act("autosac")
            self.assertTrue(s.auto_sac)
            ctx2 = SkillContext(lower=s.last_output.lower(), in_combat=False, stats={}, failed=[])
            self.assertIsNone(AutoToggleSkill().hint(s, ctx2))

    def test_hold_lantern_syncs_light_slot_and_clears_bag(self) -> None:
        from mud_lib.skills import LightManagementSkill, SkillContext

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "You are using:\n<used as light>      a torch\n<wielded>            a dagger\n90H 100M 53V >",
                "The grocer tells you, 'That'll be 76 coins, please.'\nYou now have a lantern.\n90H 100M 53V >",
                "You stop using a torch.\n90H 100M 53V >",
                "You light a lantern and hold it.\n90H 100M 53V >",
            ])
            s.act("eq")
            s.act("buy lantern")
            self.assertIn("a lantern", s.bag_items)
            s.act("remove torch")
            self.assertNotIn("used as light", s.eq_slots)
            s.act("hold lantern")
            self.assertEqual(s.eq_slots.get("used as light", {}).get("kw"), "lantern")
            self.assertNotIn("a lantern", s.bag_items)
            ctx = SkillContext(lower=s.last_output.lower(), in_combat=False, stats={}, failed=[])
            self.assertIsNone(LightManagementSkill().hint(s, ctx))

if __name__ == "__main__":
    unittest.main()
