"""Deployment choices must retain distinct, strict E2E contracts.

See [run instructions](../../e2e-test/README.md#run-the-deployment-regression-tests).
"""
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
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
    def test_anonymous_bot_search_counts_one_success_or_failure(self):
        script = r"""
set -eu
source ./common.sh
source ./edge_permission.sh
get_bot_token() { echo fixture; }
curl() { printf 200; }
_api_authed() {
    HTTP_STATUS=200
    if [[ "$2" == "/bots/search?limit=10" && -z "$4" ]]; then
        HTTP_STATUS=$anonymous_status
    fi
}
anonymous_status=$1
test_ep_bot_search
echo "$TESTS_PASSED $TESTS_FAILED $TESTS_TOTAL"
"""
        for status, expected in (("200", "2 0 2"), ("403", "1 1 2"), ("500", "1 1 2")):
            with self.subTest(status=status):
                result = subprocess.run(["bash", "-c", script, "test", status], cwd=STORIES,
                                        capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.splitlines()[-1], expected)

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
        for key in ("SECRET_ORIGIN", "CHAT_ENGINE", "AGENT_VERIFIER", "EXT_BOT_UUID"):
            result = subprocess.run(["bash", str(STORIES / "e2e.sh"), "--list"],
                                    env={**os.environ, "BCS_E2E_" + key: "typo"}, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(key.encode(), result.stderr)


class BotLifecycleTests(unittest.TestCase):
    def test_bot_fixture(self):
        script = Path(__file__).resolve().with_name("test_bot_fixture.sh")
        result = subprocess.run(["bash", str(script)], env={"PATH": os.environ["PATH"]},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("[bot-fixture] PASS", result.stdout)


class SuiteSelectionTests(unittest.TestCase):
    """Exercise the real runner and registrations without starting BCS or running stories."""

    suites = ("stories", "edge_permission", "register")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runner = Path(temp.name) / "e2e-test"
        self.runner.mkdir()
        principal_env = STORIES.parent / "local_principal_env.sh"
        (self.runner.parent / principal_env.name).symlink_to(principal_env)
        for script in STORIES.glob("*.sh"):
            if script.name != "common.sh":
                (self.runner / script.name).symlink_to(script)

        # Setup runs after all suites (including e2e.sh's inline stories) are defined.
        # Read the expected inventory directly from their arrays, not from ALL_TESTS.
        (self.runner / "common.sh").write_text(r'''
source "$ORIGINAL/common.sh"
curl() { exit 98; }
stub_suite() {
    local suite=$1 name
    shift
    for name in "$@"; do
        if ! [[ $name =~ ^[a-zA-Z_][a-zA-Z_0-9]*$ ]] || ! declare -F "$name" >/dev/null; then
            echo "Invalid or missing case: $name" >&2
            exit 97
        fi
        echo "registered:$suite:$name"
        eval "$name() { echo 'ran:$name'; assert_eq '$name' ok ok; }"
    done
}
wait_for_health() {
    stub_suite stories "${E2E_TESTS_STORIES[@]}"
    stub_suite edge_permission "${E2E_TESTS_EDGE_PERMISSION[@]}"
    stub_suite register "${E2E_TESTS_REGISTER[@]}"
}
ensure_human() { :; }
resolve_all_bot_uuids() {
    BOT_CEO_UUID=ceo BOT_PM_UUID=pm BOT_ENG_UUID=eng BOT_QA_UUID=qa BOT_CS_UUID=cs
}
cleanup_driver_groups() { echo "cleanup:$1"; }
''')

    def invoke_runner(self, *args):
        return subprocess.run(["bash", "e2e.sh", *args], cwd=self.runner, timeout=10,
                                env={"PATH": os.environ["PATH"], "ORIGINAL": str(STORIES),
                                     "TMPDIR": str(self.runner), "BCS_API_BASE_URL": "mock://offline"},
                                text=True, capture_output=True)

    def run_runner(self, *args, expected_status=0):
        result = self.invoke_runner(*args)
        self.assertEqual(result.returncode, expected_status, result.stdout + result.stderr)
        return result.stdout.splitlines()

    def test_no_suite_sweeps_existing_driver_groups(self):
        for suites in ((), ("stories",), ("edge_permission",), ("register",), ("register", "stories")):
            with self.subTest(suites=suites):
                output = self.run_runner("-t", *suites) if suites else self.run_runner()
                self.assertCountEqual([line for line in output if line.startswith("cleanup:")], [])

    def test_only_new_groups_are_cleaned_and_failures_reach_runner(self):
        with (self.runner / "common.sh").open("a") as common:
            common.write(r'''
wait_for_health() {
    stub_suite register "${E2E_TESTS_REGISTER[@]}"
    test_register_full_flow() {
        local gid
        _create_ceo_group '{}'
        _cli_create_group gid
        assert_eq 'CLI group id' "$gid" new_cli
    }
    bcs_cli() { BCS_CLI_STDOUT='  ID: new_cli'; }
}
_api_request() {
    echo "request:$1 $2"
    case "$1 $2" in
        'POST /groups') HTTP_STATUS=200; RESPONSE='{"id":"new_api"}' ;;
        'DELETE /groups/new_api?bot_id=ceo') HTTP_STATUS=200 ;;
        'GET /groups/new_api') HTTP_STATUS=404 ;;
        'DELETE /groups/new_cli?bot_id=pm') HTTP_STATUS=500 ;;
        *) exit 96 ;;
    esac
}
''')
        output = self.run_runner("-t", "register", expected_status=1)
        self.assertEqual(output.count("request:DELETE /groups/new_api?bot_id=ceo"), 1)
        self.assertIn("request:DELETE /groups/new_cli?bot_id=pm", output)
        self.assertIn("group cleanup failed id=new_cli", "\n".join(output))

    def test_fixture_cleanup_failure_reaches_summary_and_exit_status(self):
        # The case succeeds without deleting its Bot. Only runner cleanup can fail it.
        with (self.runner / "common.sh").open("a") as common:
            common.write(r'''
wait_for_health() {
    stub_suite register "${E2E_TESTS_REGISTER[@]}"
    test_register_full_flow() {
        bot_fixture_create runner-test || return 1
        echo "created:$BOT_FIXTURE_UUID"
    }
}
_api_request() {
    HTTP_STATUS=200
    case "$1 $2" in
        'GET /register/token') RESPONSE='{"token":"dummy-mint","expires_at":4102444800}' ;;
        'POST /register?'*) RESPONSE='{"bot_uuid":"bot_00000001","bot_token":"dummy-bot"}' ;;
        'DELETE /bots/bot_00000001') HTTP_STATUS=403; RESPONSE='{}' ;;
        *) exit 96 ;;
    esac
}
''')
        result = self.invoke_runner("-t", "register")
        output = result.stdout + result.stderr
        self.assertNotIn("dummy-mint", output)
        self.assertNotIn("dummy-bot", output)
        self.assertEqual(result.returncode, 1, output)
        before, _, summary = result.stdout.partition("=== Test Summary ===")
        self.assertIn("created:bot_00000001", before)
        self.assertIn("DELETE=403", before)
        self.assertRegex(summary, r"Failed: [1-9]\d*\b")

    def test_default_and_filtered_runs_match_registered_suites(self):
        default = self.run_runner()
        expected = {suite: [] for suite in self.suites}
        for line in default:
            if line.startswith("registered:"):
                _, suite, name = line.split(":")
                expected[suite].append(name)
        self.assertIn("test_register_token", expected["register"])
        self.assertIn("test_register_full_flow", expected["register"])
        self.assertIn("story_cli_operator_creates_custom_collaboration", expected["stories"])
        self.assertIn("test_ep_admission", expected["edge_permission"])
        all_names = [name for names in expected.values() for name in names]
        self.assertEqual(len(all_names), len(set(all_names)), "duplicate test registration")
        self.assertCountEqual([line for line in default if line.startswith("ran:")],
                              ["ran:" + name for name in all_names])

        listing = [line.strip() for line in self.run_runner("--list")]
        self.assertFalse(any(line.startswith(("registered:", "ran:")) for line in listing))
        for suite, names in expected.items():
            with self.subTest(suite=suite):
                self.assertEqual(listing.count(suite + ":"), 1)
                start = listing.index(suite + ":") + 1
                self.assertEqual(listing[start:start + len(names)], ["- " + name for name in names])
                filtered = self.run_runner("-t", suite)
                self.assertEqual([line for line in filtered if line.startswith("ran:")],
                                 ["ran:" + name for name in names])
        self.assertCountEqual([line for line in listing if line.startswith("- ")],
                              ["- " + name for name in all_names])

    def test_help_and_unknown_suite_advertise_all_selectors(self):
        for output in (self.run_runner("--help"), self.run_runner("-t", "unknown", expected_status=1)):
            for suite in self.suites:
                self.assertRegex("\n".join(output), rf"\b{suite}\b")
            self.assertFalse(any(line.startswith(("registered:", "ran:")) for line in output))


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
