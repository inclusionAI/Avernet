"""Deployment choices must retain distinct, strict E2E contracts.

See [run instructions](../../e2e-test/README.md#run-the-deployment-regression-tests).
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

STORIES = Path(__file__).resolve().parents[2] / "e2e-test"
sys.path.insert(0, str(STORIES))
from a2a_story import Peer
from agentpass_subbots_story import Story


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
