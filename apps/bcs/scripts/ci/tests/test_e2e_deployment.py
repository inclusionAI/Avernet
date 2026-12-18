"""Deployment choices must retain distinct, strict E2E contracts.

See [run instructions](../../e2e-test/README.md#run-the-deployment-regression-tests).
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

STORIES = Path(__file__).resolve().parents[2] / "e2e-test"
sys.path.insert(0, str(STORIES))
from a2a_story import Peer
from agentpass_subbots_story import Story
from bot_stream_slot_story import BotSocket


class _FakeBotWire:
    """Captures outgoing bytes and replays a scripted server->client stream."""

    def __init__(self, script=b""):
        self.sent = bytearray()
        self._script = script

    def sendall(self, payload):
        self.sent.extend(payload)

    def recv(self, count):
        if not self._script:
            return b""
        chunk, self._script = self._script[:count], self._script[count:]
        return chunk


def _unmasked_text_frame(payload):
    raw = json.dumps(payload).encode()
    assert len(raw) < 126
    return struct.pack("!BB", 0x81, len(raw)) + raw


class DeploymentTests(unittest.TestCase):
    def test_card_advertises_bound_interface(self):
        peer = Peer()
        peer.start()
        try:
            host, port = peer.server.server_address
            self.assertEqual(host, "127.0.0.1")
            base = f"http://{host}:{port}"
            with build_opener(ProxyHandler({})).open(base + "/agent-card.json", timeout=3) as reply:
                self.assertEqual(json.load(reply)["supportedInterfaces"][0]["url"], base + "/a2a")
        finally:
            peer.close()

    def test_no_wildcard_or_public_listener(self):
        for address in ("0.0.0.0", "8.8.8.8", "localhost", "224.0.0.1"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                Peer(bind_ip=address)

    def test_parent_rejection_requires_exact_code(self):
        story = Story("http://127.0.0.1", "test")
        for verifier, status, code in (("absent", 502, "agent_identity_unavailable"),
                                       ("present", 401, "unauthenticated")):
            with patch.dict(os.environ, BCS_E2E_AGENT_VERIFIER=verifier), patch.object(story, "request") as request:
                request.return_value = ({"data": {"error_code": code}}, {})
                story.check_parent_rejection("bot-token")
                self.assertEqual(request.call_args.args[3], status)
                request.return_value = ({"data": {"error_code": "unrelated"}}, {})
                with self.assertRaises(AssertionError):
                    story.check_parent_rejection("bot-token")

    def test_invalid_contract_is_rejected_before_setup(self):
        for key in ("SECRET_ORIGIN", "CHAT_ENGINE", "AGENT_VERIFIER"):
            result = subprocess.run(["bash", str(STORIES / "e2e.sh"), "--list"],
                                    env={**os.environ, "BCS_E2E_" + key: "typo"}, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(key.encode(), result.stderr)


class BotStreamSlotStoryTests(unittest.TestCase):
    """The streaming-slot ownership story must stay registered and wire-correct.

    The story owns a raw v2 bot WebSocket client; its wire behaviour — client
    masking, server frame parsing, close detection and response correlation —
    is exactly the part that cannot be exercised without a live BCS, so it is
    pinned here offline.
    """

    @classmethod
    def _client(cls, script=b""):
        client = BotSocket.__new__(BotSocket)
        client.conn = _FakeBotWire(script)
        return client

    def test_story_is_registered_exactly_once(self):
        result = subprocess.run(["bash", str(STORIES / "e2e.sh"), "--list"],
                                env={**os.environ, "BCS_E2E_SECRET_ORIGIN": "loopback"}, capture_output=True)
        self.assertEqual(result.returncode, 0)
        listed = [line.strip() for line in result.stdout.decode().splitlines()]
        self.assertEqual(listed.count("- story_bot_stream_slot_ownership"), 1)

    def test_outgoing_frames_are_masked_text(self):
        client = self._client()
        frame = {"type": "req", "id": "abc", "method": "bot.connect",
                 "params": {"protocol_version": 2, "token": "t", "bot_id": "b"}}
        client.send(frame)
        sent = bytes(client.conn.sent)
        self.assertEqual(sent[0], 0x81)          # FIN + text opcode
        self.assertEqual(sent[1] & 0x80, 0x80)  # client-to-server masking bit
        body = json.dumps(frame).encode()
        self.assertEqual(sent[1] & 0x7F, len(body))
        mask = sent[2:6]
        unmasked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(sent[6:]))
        self.assertEqual(unmasked, body)

    def test_server_text_frames_are_parsed(self):
        client = self._client(_unmasked_text_frame(
            {"type": "res", "id": "r1", "ok": False, "error": {"code": "already_connected"}}))
        self.assertEqual(client.read_frame()["error"]["code"], "already_connected")

    def test_receive_skips_unmatched_responses(self):
        client = self._client(
            _unmasked_text_frame({"type": "res", "id": "other", "ok": True})
            + _unmasked_text_frame({"type": "res", "id": "target", "ok": True}))
        self.assertEqual(client.receive("target")["id"], "target")

    def test_fails_closed_when_the_socket_closes_mid_story(self):
        client = self._client(struct.pack("!BB", 0x88, 0x00))
        with self.assertRaises(AssertionError):
            client.read_frame()
