#!/usr/bin/env python3
"""Bot streaming-slot ownership contract over the live bot WebSocket.

One live bot connection holds its streaming slot: while that occupant stays
connected, a second socket presenting the SAME session token is refused
`already_connected` (a live occupant is never displaced) and the surviving
owner keeps its slot and stays operational afterwards. Only then does the
story attempt a duplicate bot.connect on the SAME socket: the wire rule ends
a duplicate-identity socket after its `already_connected` reply, so that step
must come last, after every live-occupancy assertion has already been proven.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import struct
import urllib.parse
import uuid

from group_session_ws_probe import _read_upgrade_response


class BotSocket:
    """A raw v2 bot WebSocket client (upgrade handshake + text frames)."""

    def __init__(self, base: str, owner: str):
        url = urllib.parse.urlsplit(base)
        self.conn = socket.create_connection((url.hostname, url.port or 80), timeout=10)
        self.conn.settimeout(15)
        key = base64.b64encode(os.urandom(16)).decode()
        self.conn.sendall(
            ("GET /ws/bot HTTP/1.1\r\n"
             f"Host: {url.netloc}\r\n"
             "Upgrade: websocket\r\nConnection: Upgrade\r\n"
             f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
             f"X-Mock-User-Id: {owner}\r\n\r\n").encode())
        assert b"101 Switching Protocols" in _read_upgrade_response(self.conn)

    def send(self, frame):
        payload = json.dumps(frame).encode()
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", 0x81, 0x80 | length)
        elif length < 65536:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, length)
        self.conn.sendall(header + mask +
                          bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload)))

    def _read_exact(self, count):
        chunks = []
        while count:
            chunk = self.conn.recv(count)
            if not chunk:
                raise AssertionError("bot WebSocket closed mid-frame")
            chunks.append(chunk)
            count -= len(chunk)
        return b"".join(chunks)

    def read_frame(self):
        opcode, size = self._read_exact(2)
        length = size & 127
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        raw = self._read_exact(length)
        assert opcode & 15 != 8, "Bot WebSocket closed before the story completed"
        if opcode & 15 != 1:
            return {}
        return json.loads(raw)

    def receive(self, frame_id, attempts=200):
        for _ in range(attempts):
            frame = self.read_frame()
            if frame.get("type") == "res" and frame.get("id") == frame_id:
                return frame
        raise AssertionError(f"Bot never answered frame {frame_id}")

    def request(self, method, params, request_id=None):
        request_id = str(uuid.uuid4()) if request_id is None else request_id
        self.send({"type": "req", "id": request_id, "method": method, "params": params})
        return self.receive(request_id)

    def close(self):
        try:
            self.conn.close()
        except OSError:
            pass


def _verdict(frame):
    """Assert-message shape: only the verdict fields, never the frame body.

    Connect responses carry the single-use session token and the environment
    block; a failed assertion must not dump either into the CI log.
    """
    error = frame.get("error") or {}
    return f"ok={frame.get('ok')!r} error.code={error.get('code')!r}"


def _assert_socket_closed(client):
    """The wire rule closes a socket after a duplicate-identity rejection."""
    try:
        head = client.conn.recv(2)
    except OSError as exc:  # closed TCP counts as the server ending the socket
        assert False, f"socket teardown check failed: {exc.__class__.__name__}"
    if head:
        opcode = head[0] & 15
        assert opcode == 8, f"expected a close frame, got opcode {opcode:#x}"


def run(args):
    owner = args.human
    primary = BotSocket(args.base_url, owner)
    try:
        connected = primary.request("bot.connect", {"protocol_version": 2})
        assert connected.get("ok") is True, _verdict(connected)
        manager = connected["payload"]
        token, bot_uuid = manager["token"], manager["bot_uuid"]
        assert token and bot_uuid, "connect reply missing token or bot_uuid"
        print("  live owner bot connected", flush=True)

        # While the live occupant still holds the streaming slot, a second
        # socket presenting the SAME session token must be refused.
        rival = BotSocket(args.base_url, owner)
        try:
            duplicate_same_token = rival.request(
                "bot.connect",
                {"protocol_version": 2, "token": token, "bot_id": bot_uuid},
            )
            assert duplicate_same_token.get("ok") is False, _verdict(duplicate_same_token)
            assert duplicate_same_token.get("error", {}).get("code") == "already_connected", \
                _verdict(duplicate_same_token)
        finally:
            rival.close()
        print("  second socket with the same live token refused already_connected", flush=True)

        # The surviving owner keeps its streaming slot and stays operational:
        # the refused duplicate released nothing.
        status = primary.request("bot.status", {"status": "idle"})
        assert status.get("ok") is True, _verdict(status)
        print("  live owner unaffected by the refused duplicate", flush=True)

        # Only now the same-socket duplicate: the wire rule ends a
        # duplicate-identity socket right after its `already_connected` reply,
        # so this step must come last, when nothing else needs the connection.
        duplicate_same_socket = primary.request("bot.connect", {"protocol_version": 2})
        assert duplicate_same_socket.get("ok") is False, _verdict(duplicate_same_socket)
        assert duplicate_same_socket.get("error", {}).get("code") == "already_connected", \
            _verdict(duplicate_same_socket)
        _assert_socket_closed(primary)
        print("  duplicate bot.connect on the same socket rejected and its socket closed",
              flush=True)
    finally:
        primary.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--human", required=True)
    run(parser.parse_args())


if __name__ == "__main__":
    main()
