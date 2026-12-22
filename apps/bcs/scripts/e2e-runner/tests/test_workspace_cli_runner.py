"""Cross-environment Workspace product-CLI runner tests; no live request."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bcs_e2e.workspace_cli_profile import (
    validate_workspace_cli_list_profile,
    validate_workspace_cli_profile,
)
from bcs_e2e.workspace_cli_runner import WorkspaceCliRunner, WorkspaceCliRunnerError


DRIVER = "driver-bot"
MEMBER = "member-bot"
GROUP = "bcs_grp_workspace-01"
SESSION = GROUP + ":01020304"
TOKEN = "driver-token-secret"
COOKIE = "cookie-secret"


def profile_value(*, gateway=False):
    local = not gateway
    value = {
        "schema_version": 1,
        "contract": "dual-workspace-cli-profile-v1",
        "environment": {"tier": "local" if local else "preprod",
                         "id": "workspace-cli-local" if local else "workspace-cli-preprod",
                         "expected_bcs_env": "local" if local else "pre"},
        "entrypoint": {"kind": "singlebox" if local else "gateway",
                        "origin": "http://127.0.0.1:21000" if local else "https://gateway.example.com",
                        "api_face": "legacy", "manifest_face": "legacy"},
        "human": {"user_id": "owner-1"},
        "actors": {
            "driver": {"bot_id": DRIVER, "owner_id": "owner-1", "dedicated": True, "visibility": "public"},
            "member": {"bot_id": MEMBER, "owner_id": "owner-1", "dedicated": True, "visibility": "public"},
        },
        "auth": ({"kind": "owned-local-bot-tokens", "driver_token_env": "BCS_E2E_DRIVER_BOT_TOKEN"}
                 if local else {"kind": "human-cookie", "cookie_env": "BCS_E2E_HUMAN_COOKIE"}),
        "relationships": {"group": "bounded-owned-bots-retained-cli-create-get",
                          "initial_session": "retained", "cleanup": "none",
                          "participant_mode": "driver-member"},
        "policy": {"fixture_pool": "workspace-cli-pool", "exclusive_use_confirmed": True,
                    "timeout_seconds": 10, "max_response_bytes": 65536,
                    "failure_retention_hours": 24},
        "cli": {"transport": "product-cli", "command_family": "group", "api_face": "legacy"},
    }
    return value


class WorkspaceCliRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.binary = self.root / "bcs-cli"
        self.binary.write_bytes(b"#!/bin/sh\nexit 0\n")
        self.binary.chmod(0o700)
        self.digest = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        self.env = {"BCS_E2E_DRIVER_BOT_TOKEN": TOKEN, "BCS_E2E_HUMAN_COOKIE": COOKIE}
        self.state = self.root / "state"
        self.state.mkdir()

    def run_execute(self, operation, *, gateway=False, returncode=0,
                    create=None, get=None):
        profile = validate_workspace_cli_profile(profile_value(gateway=gateway))
        runner = WorkspaceCliRunner(profile, binary=self.binary,
                                     binary_sha256=self.digest, state_dir=self.state)
        command: list[str] = []
        context_state: dict[str, object] = {}

        def fake_capture(cmd, **kwargs):
            command.extend(cmd)
            environment = kwargs["environment"]
            context = Path(environment["BOT_DATA_DIR"]) / ".bcs" / "session.json"
            context_state["context"] = json.loads(context.read_text())
            context_state["cookie"] = environment.get("BCS_COOKIE")
            context_state["environment"] = environment
            if operation == "group.create":
                raw = create.encode() if create is not None else (
                    f"Group created:\n  ID: {GROUP}\n  Driver: {DRIVER}\n"
                    f"  Participants: {DRIVER},{MEMBER}\n  Session: {SESSION}\n"
                ).encode()
            else:
                raw = get.encode() if get is not None else json.dumps({
                    "id": GROUP, "driver_bot": DRIVER, "status": "active",
                    "participants": [{"bot_uuid": DRIVER}, {"bot_uuid": MEMBER}],
                    "label": "bcs-e2e-workspace-cli-create-get",
                }).encode()
            return subprocess.CompletedProcess(cmd, returncode, raw, b"")

        with patch.dict(os.environ, self.env), \
             patch("bcs_e2e.workspace_cli_runner.capture", side_effect=fake_capture) as capture:
            result = runner.execute(operation, group_id=GROUP if operation == "group.get" else None)
            capture.assert_called_once()
        return result, command, context_state, runner

    def test_public_facing_local_create_command(self):
        result, command, context, _ = self.run_execute("group.create")
        self.assertEqual(command, [str(Path(self.binary).resolve()), "--url", "http://127.0.0.1:21000",
                                    "--json", "--log-level", "error", "create-group",
                                    "--driver", DRIVER, "--participants", f"{DRIVER},{MEMBER}",
                                    "--topic", "bcs-e2e-workspace-cli-create-get"])
        self.assertEqual(context["context"], {"token": TOKEN, "bot_uuid": DRIVER,
                                                "api_base_url": "http://127.0.0.1:21000"})
        self.assertEqual(result["data"], {"group_id": GROUP, "driver_bot": DRIVER,
                                            "participants": [DRIVER, MEMBER], "session_id": SESSION})
        self.assertEqual(result["evidence"]["transport"], "PRODUCT_CLI")
        self.assertNotIn(TOKEN, json.dumps(result, sort_keys=True))

    def test_simulator_wrapper_envelope_carries_docker_launcher(self):
        profile = validate_workspace_cli_profile(profile_value())
        runner = WorkspaceCliRunner(profile, binary=self.binary,
                                    binary_sha256=self.digest,
                                    state_dir=self.state)
        with patch("bcs_e2e.workspace_cli_runner.shutil.which",
                   return_value="/opt/custom/bin/docker"), \
             patch.dict(os.environ, {"DOCKER_HOST": "unix:///tmp/fake-docker.sock",
                                     "BCS_E2E_DRIVER_BOT_TOKEN": TOKEN}, clear=False):
            credential_kind, credential = runner._credentials()
            root, context, environment = runner._context(credential_kind, credential)
        try:
            self.assertTrue(str(root).startswith(
                str(Path.home() / ".bcs-e2e" / "runner-")))
            self.assertEqual(environment["PATH"].split(":")[0], "/opt/custom/bin")
            self.assertEqual(environment["DOCKER_HOST"],
                              "unix:///tmp/fake-docker.sock")
            self.assertEqual(Path(environment["HOME"]), root / "bot")
            self.assertEqual(Path(environment["BOT_DATA_DIR"]), root / "bot")
            self.assertTrue((root / "home" / ".bcs").is_dir())
            self.assertTrue((root / "home" / ".bcs-mktmp").is_dir())
            self.assertEqual((root / "bot").stat().st_mode & 0o777, 0o777)
            self.assertEqual((root / "bot" / ".bcs").stat().st_mode & 0o777, 0o777)
            self.assertTrue((root / "bot" / ".bcs-mktmp").is_dir())
            self.assertTrue((root / "bot" / ".bcs" / "logs").is_dir())
            self.assertEqual((root / "bot" / ".bcs" / "session.json")
                             .stat().st_mode & 0o777, 0o666)
            self.assertEqual(json.loads(context.read_text()),
                             {"token": TOKEN, "bot_uuid": DRIVER,
                              "api_base_url": "http://127.0.0.1:21000"})
        finally:
            __import__("shutil").rmtree(root, ignore_errors=True)

    def test_sweep_removes_only_abandoned_launcher_roots(self):
        base = WorkspaceCliRunner._LAUNCHER_ROOT_BASE
        base.mkdir(parents=True, exist_ok=True)
        stale = base / "runner-sweeptest-stale"
        stale.mkdir(exist_ok=True)
        (stale / "marker").write_text("abandoned")
        old = __import__("time").time() - 86400 * 2
        os.utime(stale, (old, old))
        fresh = base / "runner-sweeptest-fresh"
        fresh.mkdir(exist_ok=True)
        try:
            WorkspaceCliRunner._sweep_stale_launcher_roots()
            self.assertFalse(stale.exists())
            self.assertTrue(fresh.exists())
        finally:
            __import__("shutil").rmtree(fresh, ignore_errors=True)
            __import__("shutil").rmtree(stale, ignore_errors=True)

    def test_nonzero_exit_surfaces_cli_output(self):
        profile = validate_workspace_cli_profile(profile_value())
        runner = WorkspaceCliRunner(profile, binary=self.binary,
                                    binary_sha256=self.digest,
                                    state_dir=self.state)

        def fake_capture(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 127, b"boom from cli", b"")

        with patch.dict(os.environ, self.env), \
             patch("bcs_e2e.workspace_cli_runner.capture", side_effect=fake_capture):
            with self.assertRaises(WorkspaceCliRunnerError) as caught:
                runner.execute("group.create")
        self.assertIn("returned nonzero", str(caught.exception))
        self.assertIn("boom from cli", str(caught.exception))

    def test_gateway_failure_only_projects_http_status(self):
        for stderr in (b'HTTP 401', b'{"status":401}', b'status=401'):
            runner = WorkspaceCliRunner(
                validate_workspace_cli_profile(profile_value(gateway=True)),
                binary=self.binary, binary_sha256=self.digest, state_dir=self.state)
            result = subprocess.CompletedProcess([], 1, b"private body", stderr +
                                                 b" Bearer secret " + COOKIE.encode())
            with patch.dict(os.environ, self.env), \
                 patch("bcs_e2e.workspace_cli_runner.capture", return_value=result) as capture:
                with self.assertRaises(WorkspaceCliRunnerError) as caught:
                    runner.execute("group.create")
            self.assertTrue(capture.call_args.kwargs["collect_stderr"])
            self.assertEqual(str(caught.exception), "workspace product CLI returned nonzero: HTTP 401")

    def test_cookie_gateway_get_command(self):
        result, command, context, _ = self.run_execute("group.get", gateway=True)
        self.assertEqual(command[-6:], ["--json", "--log-level", "error", "get-group",
                                         "--id", GROUP])
        self.assertEqual(context["cookie"], COOKIE)
        self.assertEqual(context["context"], {"token": "", "bot_uuid": DRIVER,
                                               "api_base_url": "https://gateway.example.com"})
        self.assertEqual(context["environment"]["tc_sdb_nenv"], "production")
        self.assertNotIn(COOKIE, json.dumps(result, sort_keys=True))

    def test_bad_create_output_blocks(self):
        bad_outputs = [
            f"Group created:\n",
            f"Group created:\n  ID: {GROUP}\n  Driver: wrong\n"
            f"  Participants: {DRIVER},{MEMBER}\n  Session: {SESSION}\n",
            f"Group created:\n  ID: {GROUP}\n  Driver: {DRIVER}\n"
            f"  Participants: {DRIVER},other\n  Session: {SESSION}\n",
            f"Group created:\n  ID: {GROUP}\n  Driver: {DRIVER}\n"
            f"  Participants: {DRIVER},{MEMBER}\n  Session: other:01020304\n",
        ]
        for output in bad_outputs:
            with self.subTest(output=output):
                with self.assertRaisesRegex(WorkspaceCliRunnerError, "output"):
                    self.run_execute("group.create", create=output)

    def test_operation_is_one_shot(self):
        _, _, _, runner = self.run_execute("group.create")
        with self.assertRaisesRegex(WorkspaceCliRunnerError, "already executed"):
            runner.execute("group.create")

    def test_nonzero_cli_blocks(self):
        with self.assertRaisesRegex(WorkspaceCliRunnerError, "nonzero"):
            self.run_execute("group.create", returncode=1)

    def list_profile(self):
        return {
            "schema_version": 1,
            "contract": "dual-workspace-cli-list-profile-v1",
            "environment": {"tier": "preprod", "id": "workspace-runner-list-preprod",
                            "expected_bcs_env": "pre"},
            "entrypoint": {"kind": "gateway", "origin": "https://gateway.example.com",
                           "api_face": "legacy", "manifest_face": "legacy"},
            "human": {"user_id": "owner-1"},
            "actors": {
                "driver": {"bot_id": DRIVER, "owner_id": "owner-1",
                           "dedicated": True, "visibility": "public"},
                "member": {"bot_id": MEMBER, "owner_id": "owner-1",
                           "dedicated": True, "visibility": "public"},
            },
            "auth": {"kind": "human-cookie-with-owned-driver-bot-token",
                     "cookie_env": "BCS_E2E_HUMAN_COOKIE",
                     "driver_token_env": "BCS_E2E_DRIVER_BOT_TOKEN"},
            "relationships": {"group": "bounded-owned-bots-retained-cli-create-list",
                              "initial_session": "retained", "cleanup": "none",
                              "participant_mode": "driver-member"},
            "policy": {"fixture_pool": "workspace-cli-list-pool",
                       "exclusive_use_confirmed": True, "timeout_seconds": 10,
                       "max_response_bytes": 65536, "failure_retention_hours": 24},
            "cli": {"transport": "product-cli", "command_family": "group",
                    "api_face": "legacy"},
        }

    def test_preprod_station_duo_positions_the_owned_bot_token_and_session_cookie(self):
        profile = validate_workspace_cli_list_profile(self.list_profile())
        runner = WorkspaceCliRunner(profile, binary=self.binary,
                                    binary_sha256=self.digest, state_dir=self.state)
        context_state: dict[str, object] = {}

        def fake_capture(cmd, **kwargs):
            environment = kwargs["environment"]
            context_path = Path(environment["BOT_DATA_DIR"]) / ".bcs" / "session.json"
            context_state["context"] = json.loads(context_path.read_text())
            context_state["cookie"] = environment.get("BCS_COOKIE")
            context_state["nenv"] = environment.get("tc_sdb_nenv")
            raw = (f"Group created:\n  ID: {GROUP}\n  Driver: {DRIVER}\n"
                   f"  Participants: {DRIVER},{MEMBER}\n  Session: {SESSION}\n").encode()
            return subprocess.CompletedProcess(cmd, 0, raw, b"")

        with patch.dict(os.environ, {"BCS_E2E_DRIVER_BOT_TOKEN": TOKEN,
                                     "BCS_E2E_HUMAN_COOKIE": COOKIE}), \
             patch("bcs_e2e.workspace_cli_runner.capture", side_effect=fake_capture):
            result = runner.execute("list.group.create")
        self.assertEqual(result["evidence"]["credential_kind"],
                         "human_cookie_with_owned_driver_bot_token")
        self.assertEqual(context_state["context"],
                         {"token": TOKEN, "bot_uuid": DRIVER,
                          "api_base_url": "https://gateway.example.com"})
        self.assertEqual(context_state["cookie"], COOKIE)
        self.assertEqual(context_state["nenv"], "production")
        self.assertNotIn(TOKEN, json.dumps(result, sort_keys=True))
        self.assertNotIn(COOKIE, json.dumps(result, sort_keys=True))

    def test_preprod_station_duo_absence_blocks_before_process(self):
        profile = validate_workspace_cli_list_profile(self.list_profile())
        runner = WorkspaceCliRunner(profile, binary=self.binary,
                                    binary_sha256=self.digest, state_dir=self.state)

        def blocked(env):
            with patch.dict(os.environ, env, clear=True), \
                 patch("bcs_e2e.workspace_cli_runner.capture") as capture:
                with self.assertRaisesRegex(WorkspaceCliRunnerError,
                                            "session bundle is absent"):
                    runner.execute("list.group.create")
                capture.assert_not_called()

        blocked({})
        blocked({"BCS_E2E_HUMAN_COOKIE": COOKIE})
        blocked({"BCS_E2E_DRIVER_BOT_TOKEN": TOKEN})

    def test_missing_credential_blocks_before_process(self):
        for gateway in (False, True):
            with self.subTest(gateway=gateway):
                profile = validate_workspace_cli_profile(profile_value(gateway=gateway))
                runner = WorkspaceCliRunner(profile, binary=self.binary,
                                            binary_sha256=self.digest, state_dir=self.state)
                with patch.dict(os.environ, {}, clear=True), \
                     patch("bcs_e2e.workspace_cli_runner.capture") as capture:
                    with self.assertRaisesRegex(WorkspaceCliRunnerError, "(?:owned Bot credential|Human Cookie) is absent"):
                        runner.execute("group.create")
                capture.assert_not_called()


if __name__ == "__main__":
    unittest.main()
