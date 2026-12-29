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


class TestMudMcp(HarnessTestCase):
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

    def test_mob_yield_and_gold_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, [
                "The quasit is dead!  R.I.P.\nYou receive 337 experience points.",
                "You get a little pile of gold coins from the corpse of the quasit.\nThere were 30 coins.",
            ])
            s.act("wait")
            s.act("get all corpse")
            self.assertIn("Top Yield Mobs: quasit (~337xp/30g)", s.map_summary())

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

    def test_hunger_remains_when_eat_followed_by_hungry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp)
            s._sync_needs_from_text("You eat a crumb.\nYou are hungry.")
            self.assertTrue(s.hungry)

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

    def test_autopilot_and_npc_role_default_to_ollama_gemma4(self) -> None:
        from unittest import mock
        import mud_lib.llm as llm_mod
        from mud_mcp import handle_tool_call

        with tempfile.TemporaryDirectory() as tmp:
            s = self._make_session(tmp, ["North\n[ Exits: s ]\n90H 100M 90V >"])
            s.apfel_cli = False
            for d in ("n", "e", "s", "w"):
                s.memory.record_move("A Nexus [e,n,s,w]", d, f"Room_{d}")
            with mock.patch.object(llm_mod, "ask_openai", return_value=("go north", "n", "")) as m_openai:
                with mock.patch.object(llm_mod, "ask_apfel_cli", side_effect=AssertionError("apfel CLI should not be default")):
                    out = s.autopilot("explore", turns=1, stop_hp=1, hint_only=False)
            self.assertIn("AUTOPILOT", out)
            m_openai.assert_called_once()
            self.assertEqual(m_openai.call_args.args[:2], (llm_mod.DEFAULT_API_URL, llm_mod.DEFAULT_MODEL))

            with mock.patch.object(
                llm_mod, "_post_chat_completion", return_value=('{"role": "vendor", "alignment": "good"}', "stop")
            ) as m_post:
                role, align = llm_mod.classify_npc_role_apfel("baker", "The baker smiles warmly.")
            self.assertEqual((role, align), ("vendor", "good"))
            self.assertEqual(m_post.call_args.args[:2], (llm_mod.DEFAULT_API_URL, llm_mod.DEFAULT_MODEL))

            with mock.patch.object(s, "autopilot", return_value="ok") as m_auto:
                text, is_err = handle_tool_call(
                    s,
                    "mud_autopilot",
                    {"goal": "hunt", "api_url": "http://localhost:11434/api/chat", "model": "gemma4:e2b-mlx", "apfel_cli": False},
                )
            self.assertFalse(is_err)
            self.assertEqual(text, "ok")
            self.assertEqual(m_auto.call_args.kwargs["model"], "gemma4:e2b-mlx")
            self.assertFalse(m_auto.call_args.kwargs["apfel_cli"])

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
            # Empty stats while resting + thirsty checks score before waking
            self.assertEqual(s._prioritized_hint([], None, {}, []), "Check recovery -> use 'score'")
            # Low HP keeps sleeping even when thirsty/hungry so recover() doesn't wake->stand->sleep loop
            self.assertEqual(s._prioritized_hint([], None, {"hp": 25, "max_hp": 90, "mv": 60, "max_mv": 95}, []), "Resting -> use 'wait'")
            # Once mv >= 24 (max(20, 25% of 95)=23) and hp >= 70%, wakes up
            self.assertEqual(s._prioritized_hint([], None, {"hp": 90, "max_hp": 90, "mv": 25, "max_mv": 95}, []), "Needs while resting -> use 'wake'")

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
            self.assertEqual(s._satisfied_edge_reqs(), {"level_1"})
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


if __name__ == "__main__":
    unittest.main()
