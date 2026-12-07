"""Pre-launch snapshots of the local auth launchers; no server is started.

Every launcher writes its configuration and builds the child environment
*before* it spawns BCS. These tests stop at that exact seam with a sentinel and
assert on the written configuration and the real child env:

- the parent process keeps its own Principal key;
- both child aliases (``AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE`` and the
  secret-backend slot ``<prefix>BCS_API_PRINCIPAL_SIGNING_KEY``) carry the one
  instance key, and a story-specific legacy variable matches it;
- ``LLVM_PROFILE_FILE`` survives the isolation, so coverage still lands in the
  runner's profile pool.

The five local-template launchers are only asserted on the child env here: the
template's full ``api.auth`` activation is the template contract test's job.

The printed-config stories overlay ``BcsConfig::default()``; their stub prints
the checked-in snapshot of a real ``bcs-caller-e2e --print-config`` run
(``e2e-test/fixtures/print-config-default.json``). Regenerate it with
``cargo build -p bcs --features test-utils --bin bcs-caller-e2e`` followed by
``./target/debug/bcs-caller-e2e --print-config | python3 -m json.tool --indent 2 >
apps/bcs/scripts/e2e-test/fixtures/print-config-default.json``; never hand-edit it.
``build_e2e_companions.sh`` re-checks this equality after it builds the caller.
"""

from __future__ import annotations

from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
E2E = HERE / "e2e-test"
REPO = HERE.parents[2]
BAILIAN = REPO / "singlebox" / "compat" / "bailian"
FIXTURE = E2E / "fixtures" / "print-config-default.json"

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(E2E))
sys.path.insert(0, str(BAILIAN))

from local_principal_env import API_AUTH_ENV, PRINCIPAL_ENV  # noqa: E402

import caller_config_storage_story  # noqa: E402
import caller_execution_story  # noqa: E402
import custom_binding_story  # noqa: E402
import delivery_fault_isolation_story  # noqa: E402
import fuse_cards_story  # noqa: E402
import group_card_story  # noqa: E402
import group_publication_fixture  # noqa: E402
import sqlite_story_server  # noqa: E402
import task_cache_story  # noqa: E402

# The bailian harness lives outside this directory tree; load it by path so a
# top-level module named ``e2e`` cannot shadow another suite's launcher.
_SPEC = spec_from_file_location("bailian_e2e", BAILIAN / "e2e.py")
bailian = module_from_spec(_SPEC)
_SPEC.loader.exec_module(bailian)

PARENT_KEY = "parent-key"
PARENT_PROFILE = "/tmp/opencode-e2e-%m-%p.profraw"
PARENT_ENV = {
    API_AUTH_ENV: PARENT_KEY,
    PRINCIPAL_ENV: PARENT_KEY,
    "LLVM_PROFILE_FILE": PARENT_PROFILE,
    "BAILIAN_API_KEY": "bailian-test-only-value",
}

API_AUTH_BLOCK = {
    "chain": ["gateway"],
    "gateway": {
        "issuers": ["gateway", "backend"],
        "audience": "bcs",
        "key_id": "bare",
        "signing_key_secret": "bcs-api-principal-signing-key",
    },
}


class LaunchBlocked(Exception):
    """Sentinel: the launcher reached its spawn point, nothing really started."""


class FakeUuid:
    def __init__(self, value: str) -> None:
        self.hex = value


class KeySource:
    """Deterministic key generator so a per-launch regeneration is visible."""

    def __init__(self, prefix: str = "generated-key") -> None:
        self.prefix = prefix
        self.values: list[str] = []

    def __call__(self) -> FakeUuid:
        value = f"{self.prefix}-{len(self.values) + 1:04d}"
        self.values.append(value)
        return FakeUuid(value)

    def token(self, size: int) -> str:
        value = f"{self.prefix}-token-{size}-{len(self.values) + 1:04d}"
        self.values.append(value)
        return value


class FakeProcess:
    """Exited cleanly: the restart path never signals a stub process."""

    returncode = 0

    def poll(self) -> int:
        return 0

    def send_signal(self, _signal) -> None:
        raise AssertionError("a stubbed BCS process must never be signalled")

    def wait(self, timeout=None) -> int:
        return 0


class StubProviderServer:
    """The provider HTTP server creation is not part of the launch seam."""

    def __init__(self, *_args) -> None:
        self.server_port = 0

    def serve_forever(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


def capture_popen(store, *, raise_sentinel=True):
    """Record argv/env and the config BCS would have loaded at this launch."""

    def fake_popen(argv, **kwargs):
        config_path = Path(argv[argv.index("-c") + 1])
        store.append({
            "argv": [str(item) for item in argv],
            "env": dict(kwargs.get("env") or {}),
            "cwd": Path(kwargs.get("cwd") or "."),
            "config": json.loads(config_path.read_text()),
        })
        if raise_sentinel:
            raise LaunchBlocked
        return FakeProcess()

    return fake_popen


class PreLaunchSnapshot(unittest.TestCase):
    def setUp(self) -> None:
        self.source = KeySource()
        for patcher in (
            mock.patch.dict(os.environ, PARENT_ENV, clear=False),
            mock.patch("uuid.uuid4", self.source),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def launched(self, module, argv):
        """Run ``module.main()`` up to the spawn seam and return its snapshot."""
        captured: list[dict] = []
        with mock.patch.object(module.subprocess, "Popen", capture_popen(captured)), \
                mock.patch.object(sys, "argv", argv):
            with self.assertRaises(LaunchBlocked):
                module.main()
        self.assertEqual(len(captured), 1, "launcher never reached its spawn seam")
        return captured[0]

    def assert_paired_env(self, env, source, *, legacy=None, prefix="BCS_SECRET_"):
        self.assertIn(PRINCIPAL_ENV, env, "launcher must pass an explicit child env")
        self.assertIn(
            prefix + "BCS_API_PRINCIPAL_SIGNING_KEY",
            env,
            "launcher must pass the secret-backend principal alias",
        )
        if legacy is not None:
            self.assertIn(legacy, env, "launcher must pass the story legacy alias")
        key = env[PRINCIPAL_ENV]
        self.assertEqual(key, env[prefix + "BCS_API_PRINCIPAL_SIGNING_KEY"])
        if legacy is not None:
            self.assertEqual(key, env[legacy])
        self.assertIn(key, source.values, "the instance key must keep a real generator")
        self.assertNotEqual(key, PARENT_KEY, "the parent key must not leak into the child")
        self.assertEqual(env["LLVM_PROFILE_FILE"], PARENT_PROFILE)
        self.assertEqual(os.environ[API_AUTH_ENV], PARENT_KEY, "parent env was mutated")
        self.assertEqual(
            os.environ[PRINCIPAL_ENV], PARENT_KEY, "parent principal env was mutated")


class LocalTemplateLaunchSnapshots(PreLaunchSnapshot):
    def test_group_publication_gateway_and_bcs_use_one_instance_key(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(group_publication_fixture.tempfile, "mkdtemp", return_value=tmp), \
                mock.patch.object(group_publication_fixture, "reserve_port", return_value=21000):
            story = group_publication_fixture.GroupPublicationFixture(Path("/nonexistent/bcs"), False)
            config = story.write_bcs_config(story.gateway_url)
            self.assertEqual(json.loads(config.read_text())["api"]["auth"], API_AUTH_BLOCK)
            with mock.patch.object(story, "spawn", side_effect=lambda process: process):
                gateway = story.start_gateway(Path(tmp) / "gateway.yaml", tls=False)
            for env in (story.bcs_env(), gateway.env):
                self.assert_paired_env(env, self.source)
                self.assertEqual(env[PRINCIPAL_ENV], story.signing_key)

    def test_group_card_story(self):
        # group_card delegates its launch to the shared sqlite_story_server
        # helper, so the spawn seam is the helper's Popen.
        captured: list[dict] = []
        with mock.patch.object(sqlite_story_server.subprocess, "Popen", capture_popen(captured)), \
                mock.patch.object(sys, "argv",
                                  ["group_card_story.py", "--binary", "/nonexistent/bcs"]):
            with self.assertRaises(LaunchBlocked):
                group_card_story.main()
        self.assertEqual(len(captured), 1, "launcher never reached its spawn seam")
        snapshot = captured[0]
        self.assert_paired_env(snapshot["env"], self.source)
        self.assertEqual(snapshot["config"]["auth"]["chain"], ["local"])

    def test_caller_config_storage_story(self):
        snapshot = self.launched(
            caller_config_storage_story,
            ["caller_config_storage_story.py", "--binary", "/nonexistent/bcs"])
        self.assert_paired_env(snapshot["env"], self.source)
        self.assertEqual(snapshot["config"]["auth"]["chain"], ["local"])

    def test_delivery_fault_isolation_story(self):
        snapshot = self.launched(
            delivery_fault_isolation_story,
            ["delivery_fault_isolation_story.py", "--binary", "/nonexistent/bcs"])
        self.assert_paired_env(snapshot["env"], self.source)
        self.assertEqual(snapshot["config"]["auth"]["chain"], ["local"])

    def test_fuse_cards_story_restarts_with_one_instance_key(self):
        class FakeStory:
            def __init__(self, *_args) -> None:
                pass

            def run(self) -> None:
                pass

        captured: list[dict] = []
        with mock.patch.object(fuse_cards_story, "Story", FakeStory), \
                mock.patch.object(fuse_cards_story, "eventually", lambda *_a, **_k: True), \
                mock.patch.object(fuse_cards_story.subprocess, "Popen",
                                  capture_popen(captured, raise_sentinel=False)), \
                mock.patch.object(sys, "argv",
                                  ["fuse_cards_story.py", "--binary", "/nonexistent/bcs"]):
            fuse_cards_story.main()
        self.assertEqual(len(captured), 2, "the restart launch must be exercised")
        first, second = (snapshot["env"][PRINCIPAL_ENV] for snapshot in captured)
        self.assertEqual(first, second, "restart rebuilt the instance key")
        for snapshot in captured:
            self.assert_paired_env(snapshot["env"], self.source)
            self.assertIn("BCS_SECRET_FUSE_CATALOG", snapshot["env"])
        self.assertTrue(captured[0]["config"]["bcsfuse"]["enabled"])

    def test_bailian_harness_server_env(self):
        directory = tempfile.TemporaryDirectory(prefix="bailian-pre-launch-")
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "profile.json").write_text(json.dumps({"model": "qwen-test"}))
        tokens = KeySource("generated-token")
        captured: list[dict] = []

        def fake_start(harness, command, name, cwd=None):
            captured.append({"command": [str(item) for item in command],
                             "env": dict(harness.env)})
            raise LaunchBlocked

        # `tomli_w` is only imported inside the harness; the JSON stand-in keeps
        # the written config inspectable before the spawn is cut off.
        writer = types.SimpleNamespace(dumps=json.dumps)
        with mock.patch.object(bailian.secrets, "token_hex", tokens.token), \
                mock.patch.dict(sys.modules, {"tomli_w": writer}), \
                mock.patch.object(bailian.Harness, "start", fake_start):
            harness = bailian.Harness(root, "claude-code", root / "binaries", {"cases": []})
            with self.assertRaises(LaunchBlocked):
                harness.server()
        self.assertEqual(len(captured), 1)
        self.assert_paired_env(captured[0]["env"], tokens)
        self.assertEqual(captured[0]["env"]["SERVER_ENV"], "local")
        written = json.loads((root / "server" / "bcs-config-local.toml").read_text())
        self.assertFalse(written["bcsfuse"]["enabled"])


class PrintedConfigLaunchSnapshots(PreLaunchSnapshot):
    """Stories that overlay ``bcs-caller-e2e --print-config`` before spawning."""

    def setUp(self) -> None:
        super().setUp()
        self.defaults = json.loads(FIXTURE.read_text())

    def printed(self):
        return json.dumps(self.defaults).encode()

    def assert_api_auth(self, config):
        self.assertEqual(config["api"]["auth"], API_AUTH_BLOCK)
        self.assertLessEqual(set(self.defaults), set(config),
                             "a printed-config story dropped default fields")

    def test_caller_execution_story_keeps_ingress_key_independent(self):
        captured: list[dict] = []
        with mock.patch.object(caller_execution_story.subprocess, "check_output",
                               return_value=self.printed()), \
                mock.patch.object(caller_execution_story, "ThreadingHTTPServer",
                                  StubProviderServer), \
                mock.patch.object(caller_execution_story.subprocess, "Popen",
                                  capture_popen(captured)):
            with self.assertRaises(LaunchBlocked):
                caller_execution_story.run_story("/nonexistent/bcs", "local")
        config, env = captured[0]["config"], captured[0]["env"]
        self.assert_api_auth(config)
        self.assert_paired_env(env, self.source, legacy="CALLER_E2E_SIGNING_KEY")
        ingress = config["channels"]["providers"]["caller-e2e"]["ingress_key"]
        self.assertNotEqual(ingress, env[PRINCIPAL_ENV],
                            "the channel ingress key must stay independent")
        self.assertEqual(config["gateway_principal"]["signing_key_env"],
                         "CALLER_E2E_SIGNING_KEY")

    def test_custom_binding_story_uses_its_prefixed_secret_backend(self):
        class StubPeer:
            def __init__(self, *_args) -> None:
                import threading
                self.base = "http://127.0.0.1:1"
                self.card = {}
                self.requests = []
                self.cancels = []
                self.card_reads = 0
                self.legacy_requests = 0
                self.lock = threading.Lock()

            def start(self) -> None:
                pass

            def close(self) -> None:
                pass

        captured: list[dict] = []
        with mock.patch.object(custom_binding_story, "Peer", StubPeer), \
                mock.patch.object(custom_binding_story.subprocess, "check_output",
                                  return_value=self.printed()), \
                mock.patch.object(custom_binding_story.subprocess, "Popen",
                                  capture_popen(captured)), \
                mock.patch.object(sys, "argv",
                                  ["custom_binding_story.py", "--binary", "/nonexistent/bcs"]):
            with self.assertRaises(LaunchBlocked):
                custom_binding_story.main()
        config, env = captured[0]["config"], captured[0]["env"]
        self.assert_api_auth(config)
        self.assert_paired_env(env, self.source, legacy="CUSTOM_E2E_SIGNING_KEY",
                               prefix="CUSTOM_E2E_")
        self.assertEqual(config["secret"]["providers"]["env"]["prefix"], "CUSTOM_E2E_")

    def test_task_cache_story_shares_the_server_env_with_the_node_probe(self):
        captured: list[dict] = []
        with mock.patch.object(task_cache_story.subprocess, "check_output",
                               return_value=self.printed()), \
                mock.patch.object(task_cache_story.subprocess, "Popen",
                                  capture_popen(captured)), \
                mock.patch.object(sys, "argv",
                                  ["task_cache_story.py", "--binary", "/nonexistent/bcs"]):
            with self.assertRaises(LaunchBlocked):
                task_cache_story.main()
        config, env = captured[0]["config"], captured[0]["env"]
        self.assert_api_auth(config)
        self.assert_paired_env(env, self.source)
        self.assertEqual(config["cache"], {"type": "task-cache-e2e"})
        self.assertIn("BCS_TASK_CACHE_DB", env)
        self.assertIn("BCS_TASK_CACHE_FIXTURE", env)


if __name__ == "__main__":
    unittest.main()
