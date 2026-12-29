"""BCS diagnostics may contain private input. Referee command output is public."""

import argparse
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from test_undercover_panel import undercover as uc


class CliPrivacyTest(unittest.TestCase):
    session = "group:game"
    private = "synthetic-private-clue"

    def check_failure(self, invoke, response, error):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(uc.subprocess, "run", return_value=response) as run, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                self.assertRaises(SystemExit) as exit_info:
            invoke()
        self.assertEqual(exit_info.exception.code, 2)
        result = json.loads(out.getvalue())
        self.assertEqual(result["error"], error)
        self.assertNotIn(self.private, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(self.private, err.getvalue())
        return result, run.call_count

    def diagnostics(self):
        # Nonzero exit with stderr, stdout only, and malformed output on exit 0.
        for code, out, err in ((1, "", self.private), (1, self.private, ""), (0, self.private, "")):
            yield subprocess.CompletedProcess([], code, out, err)

    def test_submit_failure_does_not_echo_cli_output(self):
        def submit():
            uc.submit_run(self.session, "vote.yaml", "input.json", "panel.json",
                          {"id": "panel", "title": "vote"}, [])

        for response in self.diagnostics():
            with self.subTest(response=response):
                result, calls = self.check_failure(submit, response, "SUBMIT_FAILED")
                self.assertIn(f"exit={response.returncode}", result["message"])
                self.assertEqual(calls, 1)

    def test_finish_failure_does_not_echo_cli_output_or_change_reveal(self):
        state = {"session_id": self.session, "phase": "FINISHED", "revealed_at": "2026-09-09"}
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"BOT_DATA_DIR": root}):
            uc.save_state(state)
            for response in self.diagnostics():
                with self.subTest(response=response):
                    result, calls = self.check_failure(
                        lambda: uc.cmd_finish(argparse.Namespace(session=self.session)), response, "FINISH_FAILED")
                    self.assertIn(f"exit={response.returncode}", result["message"])
                    self.assertEqual(calls, 1)
                    self.assertEqual(uc.load_state(self.session), state)

    def test_busy_slot_does_not_forward_permission_diagnostics(self):
        for field in ("reason", "message"):
            with self.subTest(field=field), patch.object(uc.time, "sleep"):
                out = json.dumps({"allowed": False, field: self.private})
                result, calls = self.check_failure(
                    lambda: uc.require_run_slot(self.session),
                    subprocess.CompletedProcess([], 0, out, ""), "RUN_SLOT_BUSY")
                self.assertEqual(calls, uc.RUN_SLOT_RETRIES)
                self.assertEqual(result["waited_seconds"], uc.RUN_SLOT_WAIT_S * (calls - 1))
