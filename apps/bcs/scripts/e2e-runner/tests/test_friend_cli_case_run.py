"""Command and report tests for the dual friendship product-CLI case."""

from __future__ import annotations

from contextlib import redirect_stdout
import hashlib
import io
import json
import os
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST_ROOT))
sys.path.insert(0, str(ROOT))
from bcs_e2e import friend_cli_case_run as friend_case_run
from bcs_e2e.case_executor import CaseExecution, StepOutcome
from bcs_e2e.cli import main
from bcs_e2e.friend_cli_case_run import dual_friend_cli_case_run
from bcs_e2e.migration_inventory import migration_plan
from bcs_e2e.profile import ConfigError
from bcs_e2e.run_state import read
from test_remote_friend_cli_accept_adapter import base_profile, standard_outputs
from test_friend_cli_runner import profile_value, COOKIE, DRIVER_TOKEN, MEMBER_TOKEN

RUN_ID = "friend-cli-run-1"
CASE_ID = "DUAL-FRIEND-CLI-ACCEPT-01"
PARENT_ID = "story_user_builds_trusted_team"


def local_profile() -> dict:
    return base_profile()


def preprod_profile() -> dict:
    return base_profile(gateway=True)


def fake_execution(*, gateway=False) -> CaseExecution:
    step = StepOutcome(
        requirement_id="FRIEND.cli-accept",
        method="execute_cli_friend_acceptance",
        status="PASS",
        data={"status": "accepted", "final_list_contains_member": True},
        evidence={"credential_kind": "human_cookie" if gateway else "owned_local_bot_token"},
        error_type=None,
    )
    execution = CaseExecution(
        case_id=CASE_ID,
        parent_id=PARENT_ID,
        status="PASS",
        steps=(step,),
        completed_count=1,
        total_count=1,
        error_type=None,
        ready_to_execute=True,
    )
    execution.validate()
    return execution


class FakeRunner:
    def __init__(self, profile, *, binary, binary_sha256, state_dir):
        self.profile = profile
        self.state_dir = Path(state_dir).resolve()


class FakeAdapter:
    def __init__(self, profile, runner):
        self.profile = profile
        self.runner = runner


class FriendCliCaseRunTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.cli_binary = self.root / "bcs-cli"
        self.cli_binary.write_bytes(b"#!/bin/sh\nexit 0\n")
        self.cli_binary.chmod(0o700)
        self.cli_sha256 = hashlib.sha256(self.cli_binary.read_bytes()).hexdigest()

    def invoke(self, *, gateway=False):
        profile = preprod_profile() if gateway else local_profile()
        profile_path = self.root / f"profile-{'preprod' if gateway else 'local'}.json"
        profile_path.write_text(json.dumps(profile), encoding="utf-8")
        state_dir = self.root / f"state-{'preprod' if gateway else 'local'}"
        expected = fake_execution(gateway=gateway)
        with patch.object(friend_case_run, "FriendCliRunner", FakeRunner), \
             patch.object(friend_case_run, "RemoteFriendCliAcceptAdapter", FakeAdapter), \
             patch.object(friend_case_run, "execute_friend_cli_accept_case",
                          lambda adapter: expected):
            report = dual_friend_cli_case_run(
                profile_path=profile_path,
                cli_binary=self.cli_binary,
                cli_binary_sha256=self.cli_sha256,
                state_dir=state_dir,
                run_id=RUN_ID,
                allow_write=True,
                confirm_run_id=RUN_ID,
            )
        return report, profile, state_dir

    def test_report_is_registered_in_the_case_inventory(self):
        rows = {row["case_id"] for row in migration_plan()[
            "cross_environment_product_cli_case_slices"]}
        self.assertIn(CASE_ID, rows)

    def test_local_run_writes_bound_sanitized_receipts(self):
        report, profile, state_dir = self.invoke()
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["case_id"], CASE_ID)
        self.assertEqual(report["parent_id"], PARENT_ID)
        self.assertEqual(report["credential_kind"], "owned_local_bot_token")
        self.assertEqual(report["remote_validation"], "NOT_RUN")
        self.assertFalse(report["grants_release_credit"])
        self.assertEqual(read(state_dir / "friend-cli-profile.json"), profile)
        self.assertEqual(read(state_dir / "friend-cli-binding.json")["case_id"], CASE_ID)
        self.assertEqual(read(state_dir / "friend-cli-run.json"), report)
        raw = json.dumps(report, sort_keys=True)
        self.assertNotIn("driver-token-secret", raw)
        self.assertNotIn("member-token-secret", raw)

    def test_preprod_report_records_cookie_kind_without_secret(self):
        report, _, _ = self.invoke(gateway=True)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["credential_kind"], "human_cookie")
        self.assertEqual(report["environment"]["entrypoint_kind"], "gateway")
        raw = json.dumps(report, sort_keys=True)
        self.assertNotIn("cookie-secret", raw)

    def test_role_credential_artifacts_and_five_command_sequence(self):
        profile = profile_value(gateway=True, roles=True)
        source = self.root / 'profile.json'
        source.write_text(json.dumps(profile))
        state = self.root / 'state'
        env = {'BCS_E2E_DRIVER_BOT_TOKEN': DRIVER_TOKEN, 'BCS_E2E_MEMBER_BOT_TOKEN': MEMBER_TOKEN,
               'BCS_E2E_HUMAN_COOKIE': COOKIE}
        outputs = iter(standard_outputs().values())
        def answer(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, json.dumps(next(outputs)).encode(), b'')
        with patch.dict(os.environ, env), patch('bcs_e2e.friend_cli_runner.capture', side_effect=answer) as cli:
            report = dual_friend_cli_case_run(
                profile_path=source, cli_binary=self.cli_binary, cli_binary_sha256=self.cli_sha256,
                state_dir=state, run_id=RUN_ID, allow_write=True, confirm_run_id=RUN_ID)
        self.assertEqual(report['status'], 'PASS')
        self.assertEqual(report['credential_kind'], 'human_cookie_with_owned_role_bot_token')
        self.assertEqual([c.kwargs['environment']['BCN_BOT_TOKEN'] for c in cli.call_args_list],
                         [MEMBER_TOKEN, DRIVER_TOKEN, MEMBER_TOKEN, MEMBER_TOKEN, DRIVER_TOKEN])
        for path in state.iterdir():
            self.assertTrue(path.is_file())
            for secret in env.values():
                self.assertNotIn(secret, path.read_text())

    def test_permissions_and_fresh_state_are_enforced(self):
        state_dir = self.root / "state"
        profile_path = self.root / "profile.json"
        profile_path.write_text(json.dumps(local_profile()), encoding="utf-8")
        with self.assertRaisesRegex(ConfigError, "explicit write permission"):
            dual_friend_cli_case_run(
                profile_path=profile_path, cli_binary=self.cli_binary,
                cli_binary_sha256=self.cli_sha256, state_dir=state_dir,
                run_id=RUN_ID, allow_write=False, confirm_run_id=RUN_ID)
        with self.assertRaisesRegex(ConfigError, "exact Run confirmation"):
            dual_friend_cli_case_run(
                profile_path=profile_path, cli_binary=self.cli_binary,
                cli_binary_sha256=self.cli_sha256, state_dir=state_dir,
                run_id=RUN_ID, allow_write=True, confirm_run_id="other")
        self.assertFalse(state_dir.exists())
        state_dir.mkdir()
        with self.assertRaisesRegex(ConfigError, "fresh private state directory"):
            dual_friend_cli_case_run(
                profile_path=profile_path, cli_binary=self.cli_binary,
                cli_binary_sha256=self.cli_sha256, state_dir=state_dir,
                run_id=RUN_ID, allow_write=True, confirm_run_id=RUN_ID)

    def test_cli_dispatch_uses_the_dual_friend_runner(self):
        state_dir = self.root / "dispatch"
        profile_path = self.root / "dispatch-profile.json"
        profile_path.write_text(json.dumps(preprod_profile()), encoding="utf-8")
        arguments = [
            "dual-friend-run",
            "--profile", str(profile_path),
            "--cli-binary", str(self.cli_binary),
            "--cli-binary-sha256", self.cli_sha256,
            "--state-dir", str(state_dir),
            "--run-id", RUN_ID,
            "--confirm-run-id", RUN_ID,
            "--allow-write",
        ]
        with patch("bcs_e2e.cli.dual_friend_cli_case_run",
                   return_value={"status": "PASS"}) as execute, \
             redirect_stdout(io.StringIO()) as stdout:
            rc = main(arguments)
        self.assertEqual(rc, 0)
        execute.assert_called_once_with(
            profile_path=profile_path,
            cli_binary=self.cli_binary,
            cli_binary_sha256=self.cli_sha256,
            state_dir=state_dir,
            run_id=RUN_ID,
            allow_write=True,
            confirm_run_id=RUN_ID,
        )
        self.assertEqual(json.loads(stdout.getvalue())["status"], "PASS")


if __name__ == "__main__":
    unittest.main()
