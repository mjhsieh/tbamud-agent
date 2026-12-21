"""Telnet client, IAC/ANSI stripping, and deterministic tbaMUD login."""

from __future__ import annotations

import re
import socket
import time

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def strip_telnet_iac(data: bytes, state: dict) -> bytes:
    """Remove Telnet IAC (0xFF) negotiation and subnegotiation sequences."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if state.get("in_sb"):
            if state.get("sb_iac"):
                state["sb_iac"] = False
                if b == 0xF0:
                    state["in_sb"] = False
                elif b == 0xFF:
                    state["sb_iac"] = True
            elif b == 0xFF:
                state["sb_iac"] = True
            i += 1
            continue

        if state.get("iac_skip", 0) > 0:
            state["iac_skip"] -= 1
            i += 1
            continue

        if state.get("pending_iac"):
            state["pending_iac"] = False
            if b == 0xFA:
                state["in_sb"] = True
            elif 0xFB <= b <= 0xFE:
                state["iac_skip"] = 1
            elif b == 0xFF:
                out.append(0xFF)
            i += 1
            continue

        if b == 0xFF:
            state["pending_iac"] = True
            i += 1
            continue

        out.append(b)
        i += 1
    return bytes(out)


class TelnetClient:
    """Non-blocking Telnet socket client with silence-debounced turn reading."""

    def __init__(self, host: str, port: int):
        self.sock = socket.create_connection((host, port), timeout=5)
        self.sock.setblocking(False)
        self.closed = False
        self.last_raw = ""
        self.iac_state = {"in_sb": False, "sb_iac": False, "pending_iac": False, "iac_skip": 0}

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, line: str):
        if self.closed:
            raise ConnectionError("Telnet connection is closed.")
        try:
            self.sock.sendall((line + "\r\n").encode("utf-8"))
        except OSError as exc:
            self.closed = True
            raise ConnectionError(f"Telnet send failed: {exc}") from exc

    def read_turn(self, debounce: float = 0.45, max_wait: float = 4.0) -> str:
        if self.closed:
            raise ConnectionError("Telnet connection is closed.")
        start = time.monotonic()
        last_data = None
        chunks = []

        while True:
            got = False
            while True:
                try:
                    data = self.sock.recv(8192)
                    if not data:
                        self.closed = True
                        if chunks:
                            break
                        raise ConnectionError("Telnet peer closed the connection (EOF).")
                    cleaned = strip_telnet_iac(data, self.iac_state)
                    if cleaned:
                        chunks.append(cleaned)
                        got = True
                except BlockingIOError:
                    break

            now = time.monotonic()
            if got:
                last_data = now
            elif self.closed or (chunks and last_data is not None and (now - last_data) >= debounce):
                break

            if (now - start) >= max_wait:
                break
            time.sleep(0.05)

        raw_text = b"".join(chunks).decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "")
        self.last_raw = raw_text
        return ANSI_RE.sub("", raw_text)


def login_tbamud(client: TelnetClient, name: str, password: str, char_class: str, log_fn=print) -> str:
    """Drive tbaMUD login/character-creation prompts deterministically."""
    sent_enter_game = False
    for _ in range(25):
        chunk = client.read_turn(debounce=0.5, max_wait=4.0).strip()
        if not chunk:
            continue
        log_fn(f"[SERVER]\n{chunk}\n")
        if "Wrong password." in chunk:
            raise RuntimeError(f"Login failed for {name!r}: wrong password.")
        if sent_enter_game:
            return chunk
        if "Reconnecting." in chunk:
            client.send("look")
            return client.read_turn(debounce=0.45, max_wait=3.5).strip()

        reply = None
        is_secret = False
        if "By what name do you wish to be known?" in chunk:
            reply = name
        elif "Did I get that right" in chunk:
            reply = "y"
        elif "Give me a password for" in chunk or "Password:" in chunk:
            reply = password
            is_secret = True
        elif "Please retype password:" in chunk:
            reply = password
            is_secret = True
        elif "What is your sex" in chunk or "What IS your sex" in chunk:
            reply = "m"
        elif "Class:" in chunk:
            reply = char_class
        elif "*** PRESS RETURN:" in chunk:
            reply = ""
        elif "Make your choice:" in chunk:
            reply = "1"
            sent_enter_game = True

        if reply is not None:
            log_fn(f"[LOGIN ->] {'********' if is_secret else reply}")
            client.send(reply)

    raise RuntimeError("Exceeded maximum login steps without entering the game.")
