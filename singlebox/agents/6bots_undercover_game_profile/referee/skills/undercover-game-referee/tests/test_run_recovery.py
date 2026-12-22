"""Exercise the referee CLI against a recording BCS adapter, using real state files."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shlex
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from test_undercover_panel import SCRIPT, undercover as uc


class RunRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"BOT_DATA_DIR": directory.name})
        env.start()
        self.addCleanup(env.stop)
        state = json.loads((Path(__file__).parent / "fixtures/flow_baseline.json").read_text())[0]["state"]
        state.update(phase="AWAIT_START", round=0, rounds=[], pending_ping=None, result=None)
        self.session = state["session_id"]
        self.manager = state["referee_uuid"]
        self.ids = {"session_id": self.session, "group_id": state["group_id"]}
        uc.save_state(state)
        self.runs = {}
        self.results = {}
        self.active = None
        self.permission = {}
        self.posts = 0
        self.mode = "success"
        mock_cli = patch.object(uc, "bcs_cli", side_effect=self.cli)
        mock_cli.start()
        self.addCleanup(mock_cli.stop)

    def cli(self, flag, service, action, *args):
        self.assertEqual((flag, service), ("--json", "collaborate"))
        if action == "permission":
            self.assertEqual(args, ("--session", self.session))
            return 0, json.dumps({
                **self.ids, "caller_bot_id": self.manager, "allowed": self.active is None,
                "active_run_id": self.active, **self.permission,
            }), ""
        if action == "query":
            self.assertEqual(args[0], "--run")
            run_id = args[1]
            if args[2] == "--result":
                if summary := self.results.get(run_id):
                    return 0, json.dumps(summary), ""
            else:
                self.assertEqual(args[2], "--submission-id")
                run = self.runs.get(run_id)
                if run and run["input"]["submission_id"] == args[3]:
                    return 0, json.dumps({"run": {k: v for k, v in run.items() if k != "input"}}), ""
            return 1, "", "private-query-error"
        self.assertEqual(action, "run")
        self.posts += 1
        inputs = json.loads(Path(args[args.index("--input") + 1][1:]).read_text())
        state = self.state()
        self.assertEqual(inputs["submission_id"], state["pending_submission"]["submission_id"])
        run_id = f"run-{self.posts}"
        self.active = run_id
        self.runs[run_id] = {
            **self.ids, "created_by": self.manager, "run_id": run_id, "input": inputs,
        }
        if self.mode == "crash":
            raise SystemExit(99)
        if self.mode == "lost":
            return 1, "", "secret-submit-error"
        if self.mode == "missing_id":
            return 0, json.dumps({"nodes": [{"run_id": "fake"}], "run_id": "fake"}), ""
        if self.mode == "foreign":
            self.active = "different"
            return 0, json.dumps({"run": {**self.runs[run_id], "created_by": "foreign"}}), ""
        if self.mode == "empty_slot":
            self.active = None
            return 1, "private-human-input", "secret-submit-error"
        return 0, json.dumps({"run": self.runs[run_id]}), ""

    def invoke(self, command, *args, ok=True, include_session=True):
        stdout = io.StringIO()
        session_args = ["--session", self.session] if include_session else []
        with patch("sys.argv", [str(SCRIPT), command, *session_args, *args]), \
                contextlib.redirect_stdout(stdout):
            try:
                uc.main()
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        for forbidden in ("private-query-error", "private-human-input", "secret-submit-error",
                          "private-artifact", "private-cancellation", *self.state()["words"].values()):
            self.assertNotIn(forbidden, stdout.getvalue())
        result = json.loads(stdout.getvalue())
        self.assertEqual(result["ok"], ok, result)
        return result

    def state(self):
        return uc.load_state(self.session)

    def terminal(self, **changes):
        run = self.state()["current_run"]
        self.active = None
        phase = "发言" if run["kind"] == "speak" else "投票"
        prefix = "PK " if run["stage"] == "pk" else ""
        self.results[run["run_id"]] = {
            **self.ids, "creator_bot_id": self.manager, "run_id": run["run_id"],
            "status": "failed", "reason": "node_failed", "node_id": run["kind"] + "_1",
            "attempt": 0, "workflow": f"谁是卧底 第{run['round']}轮 {prefix}{phase}",
            "completed_nodes": [], **changes,
        }
        return self.notice(run["run_id"])

    def notice(self, run_id, sender="bcs_state_machine", recipient="referee-1"):
        return ("--run-id", run_id, "--sender", sender, "--recipient", recipient)

    def reopen(self, command):
        notice = self.terminal()
        status = self.invoke("status", *notice)
        self.assertEqual(status["recovery"], "retry")
        args = shlex.split(status["next_action"])
        self.assertEqual(args[:5], ["python3", "skills/undercover-game-referee/scripts/undercover.py",
                                    command, "--session", self.session])
        result = self.invoke(command, *args[5:])
        self.assertTrue(result["submitted"])
        self.assertEqual(result["attempt"], 2)
        self.assertNotEqual(result["run_id"], notice[1])
        replay = self.invoke(command, *args[5:])
        self.assertFalse(replay["submitted"])
        self.assertEqual(replay["replacement_run_id"], result["run_id"])
        return result

    def test_text_only_status_uses_authenticated_result_session_and_never_guesses(self):
        self.invoke("open-round")
        notice = self.terminal()
        # No session ID in the LLM-facing Group Context header.
        with patch.dict(os.environ, {"BCS_SESSION_ID": "different:session"}):
            uc.bcs_cli.reset_mock()
            status = self.invoke("status", *notice, include_session=False)
            self.assertEqual(status["session"], self.session)
            self.assertEqual(status["recovery"], "retry")
            self.assertEqual(uc.bcs_cli.call_count, 1)
            self.assertIn("--session " + self.session, status["next_action"])
            result = self.invoke("open-round", "--session", "  ", "--retry", *notice, ok=False)
            self.assertEqual(result["error"], "NO_SESSION")
            for source in (self.notice("fake", sender="human_001"), self.notice("fake", recipient=""),
                           self.notice("--help"), ("--run-id", "fake")):
                result = self.invoke("status", *source, include_session=False, ok=False)
                self.assertIn(result["error"], ("INVALID_SOURCE", "BAD_ARGS"))
                self.assertNotIn("session", result)
            self.assertEqual(uc.bcs_cli.call_count, 1)
            wrong_recipient = self.notice("run-1", recipient="another-manager")
            result = self.invoke("status", *wrong_recipient, include_session=False, ok=False)
            self.assertEqual(result["error"], "UNVERIFIED_RESULT")
            self.assertNotIn("session", result)

    def test_localized_recipient_must_match_both_creator_and_game(self):
        self.manager = "谁是卧底主持人"
        uc.save_state({**self.state(), "referee_uuid": self.manager})
        self.invoke("open-round")
        self.terminal()
        notice = self.notice("run-1", recipient=self.manager)
        wrong = self.notice("run-1", recipient="另一位主持人")
        self.assertEqual(self.invoke("status", *wrong)["recovery"], "ignored")
        self.assertEqual(self.invoke("status", *wrong, include_session=False, ok=False)["error"],
                         "UNVERIFIED_RESULT")
        status = self.invoke("status", *notice, include_session=False)
        self.assertEqual(status["recovery"], "retry")
        command = shlex.split(status["next_action"])
        self.assertEqual(command[command.index("--recipient") + 1], self.manager)
        self.assertTrue(self.invoke("open-round", *command[5:])["submitted"])

    def test_retries_and_late_outputs_never_infer_a_session(self):
        self.invoke("open-round")
        self.terminal()
        before = self.state()
        with patch.dict(os.environ, {"BCS_SESSION_ID": self.session}):
            uc.bcs_cli.reset_mock()
            for command in ("open-round", "open-vote", "speeches-set", "votes-set"):
                args = ("--retry",) if command.startswith("open-") else (
                    "--round", "1", "--stage", "regular", "--attempt", "1", "--json", "{}")
                result = self.invoke(command, *args, include_session=False, ok=False)
                self.assertEqual(result["error"], "NO_SESSION")
            uc.bcs_cli.assert_not_called()
        self.assertEqual(self.state(), before)

    def submit(self, votes=(), attempt=1, stage="regular", ok=True):
        if votes:
            values = {str(i): f"我投{n}号" for i, n in enumerate(votes, 1)}
        else:
            order = uc.current_stage(self.state())["order"] if stage == "pk" else range(1, 7)
            values = {str(n): "有时能见到" for n in order}
        result = self.invoke("votes-set" if votes else "speeches-set", "--json", json.dumps(values),
                             "--round", "1", "--stage", stage, "--attempt", str(attempt), ok=ok)
        if ok:
            self.active = None
        return result

    def test_regular_and_pk_retries_share_budget_and_stale_artifacts_cannot_advance(self):
        self.invoke("open-round")
        self.assertEqual(self.reopen("open-round")["retry_count"], 1)
        self.assertEqual(self.submit(ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.invoke("speeches-set", "--json", "{}", ok=False)["error"], "STALE_ATTEMPT")
        self.submit(attempt=2)
        ordinary = self.invoke("open-vote")
        tie = [3, 3, 1, 1, 3, 1]
        self.assertEqual(self.submit(tie)["phase"], "AWAIT_PK_SPEAK_START")
        old = self.notice(ordinary["run_id"])
        self.assertEqual(self.invoke("status", *old)["recovery"], "ignored")
        self.assertFalse(self.invoke("open-vote", "--retry", *old)["submitted"])
        self.assertIn("open-round", self.invoke("status")["next_action"])
        self.assertEqual(self.invoke("open-round")["phase"], "PK_SPEAK_RUNNING")
        self.submit(stage="pk")
        self.invoke("open-vote")
        self.assertEqual(self.reopen("open-vote")["retry_count"], 2)
        self.assertEqual(self.submit(tie, ok=False)["error"], "WRONG_STAGE")
        self.assertEqual(self.submit(tie, stage="pk", ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.submit(tie, 2, "pk")["phase"], "AWAIT_NEXT_ROUND")
        next_round = self.invoke("open-round")
        self.assertEqual((next_round["round"], next_round["retry_count"]), (2, 0))

    def test_old_regular_votes_rejected_and_new_votes_enter_pk(self):
        self.invoke("open-round")
        self.submit()
        self.invoke("open-vote")
        self.reopen("open-vote")
        tie = [3, 3, 1, 1, 3, 1]
        self.assertEqual(self.submit(tie, ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.submit(tie, 2)["phase"], "AWAIT_PK_SPEAK_START")
        self.invoke("open-round")
        self.assertEqual(self.reopen("open-round")["phase"], "PK_SPEAK_RUNNING")
        self.assertEqual(self.submit(stage="pk", ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.submit(attempt=2, stage="pk")["phase"], "AWAIT_PK_VOTE_START")

    def test_manual_and_automatic_limit_is_two_then_fail_closed(self):
        self.invoke("open-round")
        self.terminal(reason="human_timeout")
        self.assertEqual(self.invoke("open-round", "--retry")["retry_count"], 1)
        notice = self.terminal()
        self.assertEqual(self.invoke("open-round", "--retry", *notice)["retry_count"], 2)
        notice = self.terminal()
        self.assertEqual(self.invoke("status", *notice)["recovery"], "exhausted")
        for extra in (notice, ()):
            result = self.invoke("open-round", "--retry", *extra)
            self.assertEqual(result["recovery"], "exhausted")
            self.assertIn("两次", result["next_action"])
            self.assertFalse(result["submitted"])
        self.assertEqual(self.posts, 3)
        self.assertEqual(self.submit(attempt=3, ok=False)["error"], "STALE_ATTEMPT")

    def test_misordered_commands_do_not_change_phase_or_consume_an_attempt(self):
        before = self.state()
        for command, args in (("open-vote", []), ("open-round", ["--retry"]), ("open-vote", ["--retry"])):
            self.assertEqual(self.invoke(command, *args, ok=False)["error"], "WRONG_PHASE")
            self.assertEqual(self.state(), before)
        self.permission["caller_bot_id"] = "wrong"
        self.assertEqual(self.invoke("open-round", ok=False)["error"], "PERMISSION_MISMATCH")
        self.assertEqual(self.state(), before)
        self.permission.clear()
        result = self.invoke("open-round")
        self.assertEqual((result["round"], result["attempt"], self.posts), (1, 1, 1))
        self.assertEqual(self.invoke("render-speak-run", "--retry", ok=False)["error"], "RUN_BOUND")

    def test_forged_source_unverified_summary_and_user_abort_never_reopen(self):
        self.invoke("open-round")
        before = self.state()
        self.terminal()
        for notice in (self.notice("run-1", sender="human_1"), self.notice("run-1", recipient="bot"),
                       self.notice("other"), ("--run-id", "run-1"), ("--sender", "bcs_state_machine")):
            self.assertEqual(self.invoke("status", *notice)["recovery"], "ignored")
            self.assertFalse(self.invoke("open-round", "--retry", *notice)["submitted"])
        for mismatch in ({"session_id": "other"}, {"group_id": "other"}, {"creator_bot_id": "other"},
                         {"status": "running"}, {"run_id": "other"}, {"workflow": "谁是卧底 第1轮 投票"},
                         {"reason": "unknown"}):
            notice = self.terminal(**mismatch)
            self.assertEqual(self.invoke("status", *notice)["recovery"], "unverified")
            self.assertFalse(self.invoke("open-round", "--retry", *notice)["submitted"])
        self.results.clear()
        self.assertEqual(self.invoke("status", *notice)["recovery"], "unverified")
        self.assertEqual(self.state(), before)
        notice = self.terminal(status="aborted", reason="user_aborted", cancellation="private-cancellation")
        self.assertEqual(self.invoke("status", *notice)["recovery"], "cancelled")
        for extra in (notice, ()):
            result = self.invoke("open-round", "--retry", *extra)
            self.assertEqual(result["recovery"], "cancelled")
            self.assertFalse(result["submitted"])
        self.assertEqual(self.posts, 1)

    def test_lost_response_and_missing_nested_run_id_reconcile_by_exact_submission(self):
        self.mode = "lost"
        self.assertEqual(self.invoke("open-round")["run_id"], "run-1")
        self.mode = "missing_id"
        result = self.reopen("open-round")
        self.assertEqual((result["run_id"], result["retry_count"]), ("run-2", 1))
        self.assertNotIn("pending_submission", self.state())
        self.assertEqual(self.posts, 2)

    def test_unrelated_active_run_or_free_slot_does_not_prove_anything(self):
        self.mode = "foreign"
        self.assertEqual(self.invoke("open-round", ok=False)["error"], "SUBMISSION_PENDING")
        pending = self.state()
        self.assertEqual((pending["phase"], pending["round"]), ("AWAIT_START", 0))
        for active in ("different", None):
            self.active = active
            self.assertEqual(self.invoke("status")["recovery"], "pending")
            self.assertFalse(self.invoke("open-round")["submitted"])
            self.assertEqual(self.state(), pending)
        self.assertEqual(self.posts, 1)
        self.active = "run-1"
        self.assertEqual(self.invoke("status")["recovery"], "reconciled")
        self.assertEqual(self.state()["current_run"]["run_id"], "run-1")

    def test_process_exit_with_accepted_submission_reconciles_once_on_next_status(self):
        self.invoke("open-round")
        notice = self.terminal()
        self.mode = "crash"
        with self.assertRaises(SystemExit) as raised:
            uc.open_run(argparse.Namespace(session=self.session, retry=True), "speak")
        self.assertEqual(raised.exception.code, 99)
        self.assertEqual(self.state()["current_run"]["run_id"], "run-1")
        self.assertEqual(self.submit(ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.invoke("status")["recovery"], "reconciled")
        self.assertFalse(self.invoke("open-round", "--retry", *notice)["submitted"])
        self.assertEqual(self.invoke("status")["retry_count"], 1)
        self.assertEqual(self.posts, 2)

    def test_collect_or_tally_can_prove_pending_submission_after_process_exit(self):
        self.mode = "crash"
        for kind in ("speak", "vote"):
            with self.assertRaises(SystemExit):
                uc.open_run(argparse.Namespace(session=self.session, retry=False), kind)
            self.assertIn("pending_submission", self.state())
            result = self.submit() if kind == "speak" else self.submit([3, 3, 1, 1, 3, 1])
            self.assertEqual(result["phase"], "AWAIT_VOTE_START" if kind == "speak" else "AWAIT_PK_SPEAK_START")
            self.assertNotIn("pending_submission", self.state())
        self.assertEqual(self.posts, 2)

    def test_failed_intent_write_never_attempts_submission(self):
        before = self.state()
        with patch.object(os, "replace", side_effect=OSError("write failed")):
            with self.assertRaises(OSError):
                self.invoke("open-round")
        self.assertEqual(self.posts, 0)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.invoke("open-round")["attempt"], 1)

    def test_unavailable_advisory_lock_fails_closed(self):
        with patch("fcntl.flock", side_effect=OSError("unavailable")):
            self.assertEqual(self.invoke("open-round", ok=False)["error"], "LOCK_UNAVAILABLE")
        self.assertEqual(self.posts, 0)

    def test_multiple_matching_candidates_keep_intent_unresolved(self):
        self.mode = "empty_slot"
        self.invoke("open-round", ok=False)
        self.active = "second"
        self.runs["second"] = {**self.runs["run-1"], "run_id": "second"}
        before = self.state()
        self.assertEqual(self.invoke("status", *self.notice("run-1"))["recovery"], "pending")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.posts, 1)

    def test_terminal_notice_can_reconcile_when_free_slot_cannot(self):
        self.mode = "empty_slot"
        self.assertEqual(self.invoke("open-round", ok=False)["error"], "SUBMISSION_PENDING")
        self.assertEqual(self.invoke("status")["recovery"], "pending")
        self.results["run-1"] = {
            **self.ids, "creator_bot_id": self.manager, "run_id": "run-1", "workflow": "unknown",
            "status": "failed", "reason": "startup_failed",
        }
        notice = self.notice("run-1")
        self.assertEqual(self.invoke("status", *notice)["recovery"], "retry")
        self.mode = "success"
        self.assertEqual(self.invoke("open-round", "--retry", *notice)["run_id"], "run-2")

    def test_concurrent_notice_sees_durable_intent_while_submission_is_unlocked(self):
        self.invoke("open-round")
        self.terminal()
        ready, release = Event(), Event()
        args = argparse.Namespace(session=self.session, retry=True, sender="bcs_state_machine",
                                  recipient=self.manager, run_id="run-1")
        submit = uc.submit_run

        def pause(*params):
            ready.set()
            if not release.wait(5):
                raise AssertionError("CLI still holds the game lock")
            return submit(*params)

        with patch.object(uc, "submit_run", side_effect=pause), ThreadPoolExecutor(2) as workers:
            first = workers.submit(uc.open_run, args, "speak")
            try:
                self.assertTrue(ready.wait(3))
                second = workers.submit(uc.open_run, args, "speak").result(timeout=3)
                self.assertEqual(second["recovery"], "pending")
                self.assertFalse(second["submitted"])
            finally:
                release.set()
            self.assertTrue(first.result(timeout=3)["submitted"])
        self.assertEqual(self.invoke("status")["retry_count"], 1)
        self.assertEqual(self.posts, 2)


if __name__ == "__main__":
    unittest.main()
