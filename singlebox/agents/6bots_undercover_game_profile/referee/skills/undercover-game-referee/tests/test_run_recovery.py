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

real_cli = uc.bcs_cli


class RunRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"BOT_DATA_DIR": directory.name})
        env.start()
        self.addCleanup(env.stop)
        state = json.loads((Path(__file__).parent / "fixtures/flow_baseline.json").read_text())[0]["state"]
        state.update(phase="AWAIT_START", round=0, rounds=[], pending_ping=None, result=None)
        for seat in state["seats"]:
            seat["eliminated_round"] = None
        self.session = state["session_id"]
        self.manager = state["referee_uuid"]
        self.ids = {"session_id": self.session, "group_id": state["group_id"]}
        uc.save_state(state)
        self.runs = {}
        self.results = {}
        self.active = None
        self.active_node = None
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
                "reason_code": "state_machine_run_active" if self.active else "allowed",
                "active_run_id": self.active,
                **({"active_creator_node": self.active_node} if self.active and self.active_node else {}),
                **self.permission,
            }), ""
        if action == "query":
            self.assertEqual(args[0], "--run")
            run_id = args[1]
            if args[2] == "--result":
                if summary := self.results.get(run_id):
                    return 0, json.dumps(summary), ""
                return 1, "", "State-machine request failed (404 Not Found): private-query-error"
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
        kind = state["pending_submission"]["scope"]["kind"]
        self.active_node = {"node_id": {"speak": "collect", "vote": "tally"}[kind], "attempt": 0}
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

    def terminal(self, run=None, **changes):
        if run is None:
            run = self.state()["current_run"]
        self.active = None
        self.runs[run["run_id"]].pop("completed", None)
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
            # Normal echoes follow completion. Tests that inject a failure
            # before the final reply revoke this receipt in terminal().
            self.runs[self.active]["completed"] = True
            self.active = None
        return result

    def test_failed_collect_and_tally_cannot_write_before_notice(self):
        for command, node, ballots in (("open-round", "collect", ()),
                                        ("open-vote", "tally", [3, 3, 1, 3, 3, 3])):
            with self.subTest(node=node):
                self.invoke(command)
                notice = self.terminal(node_id=node)
                before = self.state()
                self.assertEqual(self.submit(ballots, ok=False)["error"], "STALE_ATTEMPT")
                self.assertEqual(self.state(), before)
                self.assertEqual(self.invoke("status", *notice)["recovery"], "retry")
                retry = self.invoke(command, "--retry", *notice)
                self.assertEqual((retry["phase"], retry["attempt"]), (before["phase"], 2))
                self.assertFalse(self.invoke(command, "--retry", *notice)["submitted"])
                self.assertEqual(self.posts, 2 if node == "collect" else 4)
                self.submit(ballots, attempt=2)

    def test_active_run_alone_cannot_authorize_a_failed_or_replaced_node(self):
        for command, ballots in (("open-round", ()), ("open-vote", [3, 3, 1, 3, 3, 3])):
            self.invoke(command)
            before = self.state()
            waiting = self.active_node
            for node in (None, "invalid", {"node_id": "other", "attempt": 0},
                         {"node_id": waiting["node_id"]}, {**waiting, "attempt": False},
                         {**waiting, "attempt": 1}):
                with self.subTest(command=command, node=node):
                    self.active_node = node
                    self.assertEqual(self.submit(ballots, ok=False)["error"], "STALE_ATTEMPT")
                    self.assertEqual(self.state(), before)
            self.active_node = waiting
            self.submit(ballots)

    def test_stale_node_does_not_consume_the_reconnected_creators_notice(self):
        self.invoke("open-round")
        notice = self.terminal(node_id="collect")
        before = self.state()
        stale = self.submit(ok=False)
        self.assertEqual(stale["error"], "STALE_ATTEMPT")
        self.assertIn("[State Machine Run Result]", stale["message"])
        self.assertIn("status", stale["message"])
        self.assertNotIn("next_action", stale)
        self.assertNotIn("--retry", stale["message"])
        self.assertEqual(self.state(), before)
        forged = self.notice(notice[1], sender="human_001")
        self.assertEqual(self.invoke("status", *forged)["recovery"], "ignored")
        result = self.invoke("status", *notice, include_session=False)
        self.assertEqual(result["recovery"], "retry")
        action = shlex.split(result["next_action"])[2:]
        self.assertEqual(action[:4], ["open-round", "--session", self.session, "--retry"])
        self.assertTrue(self.invoke(*action, include_session=False)["submitted"])
        self.assertEqual(self.invoke("status", *notice, include_session=False)["recovery"], "ignored")
        self.assertFalse(self.invoke(*action, include_session=False)["submitted"])
        self.assertEqual(self.posts, 2)

    def test_outputs_require_positive_evidence_of_the_bound_active_run(self):
        self.invoke("open-round")
        before = self.state()
        for mismatch in ({"session_id": "other"}, {"caller_bot_id": "wrong"}, {"group_id": "other"},
                         {"active_run_id": "other"}, {"allowed": True}, {"reason_code": "session_not_running"}):
            with self.subTest(mismatch=mismatch):
                self.permission = mismatch
                self.assertEqual(self.submit(ok=False)["error"], "STALE_ATTEMPT")
                self.assertEqual(self.state(), before)
        with patch.object(uc, "bcs_cli", return_value=(1, "", "private-query-error")):
            self.assertEqual(self.submit(ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.state(), before)
        self.permission = {}
        self.submit()

    def test_run_failing_during_receipt_reconciliation_cannot_settle(self):
        self.mode = "crash"
        with self.assertRaises(SystemExit):
            uc.open_run(argparse.Namespace(session=self.session, retry=False), "speak")

        def fail_after_lookup(*args):
            response = self.cli(*args)
            if "--submission-id" in args:
                self.active = None
            return response

        with patch.object(uc, "bcs_cli", side_effect=fail_after_lookup):
            self.assertEqual(self.submit(ok=False)["error"], "STALE_ATTEMPT")
        self.assertEqual(self.state()["current_run"]["run_id"], "run-1")
        self.assertEqual(self.state()["rounds"][0]["speeches"], {})
        notice = self.terminal(node_id="collect")
        self.assertEqual(self.invoke("status", *notice)["recovery"], "retry")

    def continuation(self, run, node, command):
        notice = self.terminal(run, node_id=node)
        before = self.state()
        decision = self.invoke("status", *notice, include_session=False)
        self.assertEqual(decision["recovery"], "continue")
        self.assertEqual(decision["phase"], before["phase"])
        self.assertEqual(self.state()["rounds"], before["rounds"])
        self.assertEqual(self.state()["seats"], before["seats"])
        self.assertEqual(self.invoke("status", *notice)["recovery"], "ignored")
        action = shlex.split(decision["next_action"])
        self.assertEqual(action[2:5], [command, "--session", self.session])
        self.assertNotIn("--retry", action)
        self.assertIn(run["run_id"], action)
        return action[2:]

    def test_settled_regular_and_pk_failures_continue_once_even_at_retry_limit(self):
        self.invoke("open-round")
        self.reopen("open-round")
        self.terminal()
        self.invoke("open-round", "--retry")
        tie = [3, 3, 1, 1, 3, 1]
        previous_action = []
        for stage in ("regular", "pk"):
            run = self.state()["current_run"]
            self.submit(attempt=run["attempt"], stage=stage)
            action = self.continuation(run, "collect", "open-vote")
            if previous_action:
                # Both stages now permit open-vote. The old Run still cannot start it.
                self.assertFalse(self.invoke(*previous_action, include_session=False)["submitted"])
            previous_action = action
            vote = self.invoke(*action, include_session=False)
            self.assertEqual((vote["stage"], vote["retry_count"]), (stage, 2))
            self.assertFalse(self.invoke(*action, include_session=False)["submitted"])
            run = self.state()["current_run"]
            self.submit(tie, stage=stage)
            action = self.continuation(run, "tally", "open-round")
            result = self.invoke(*action, include_session=False)
            expected = ("pk", 1, 2) if stage == "regular" else ("regular", 2, 0)
            self.assertEqual((result["stage"], result["round"], result["retry_count"]), expected)
            self.assertEqual(self.invoke("status", *self.notice(run["run_id"]))["recovery"], "ignored")
        self.assertEqual(self.posts, 7)
        self.assertEqual(len(uc.alive_seats(self.state())), 6)

    def settle_ballots(self, votes):
        self.invoke("open-round")
        self.submit()
        self.invoke("open-vote")
        run = self.state()["current_run"]
        self.submit(votes)
        return run

    def test_tally_failure_after_elimination_resumes_only_the_eulogy(self):
        run = self.settle_ballots([4, 1, 1, 1, 1, 1])
        action = self.continuation(run, "tally", "render-ping")
        ping = self.invoke(*action, include_session=False)
        self.assertEqual((ping["kind"], ping["seat"]), ("eulogy", 1))
        self.assertEqual(self.invoke(*action, include_session=False)["recovery"], "ignored")
        self.assertEqual(self.invoke("render-ping")["recovery"], "ignored")
        self.assertIn("不重复派发", self.invoke("status")["next_action"])
        self.assertEqual(self.invoke("status", *self.notice(run["run_id"]))["recovery"], "ignored")
        self.assertEqual(len(uc.alive_seats(self.state())), 5)
        self.assertEqual(self.posts, 2)

    def test_eulogy_already_rendered_by_normal_path_ignores_late_notice(self):
        run = self.settle_ballots([4, 1, 1, 1, 1, 1])
        self.assertEqual(self.invoke("render-ping")["kind"], "eulogy")
        notice = self.terminal(run, node_id="tally")
        self.assertEqual(self.invoke("status", *notice)["recovery"], "ignored")
        self.assertNotIn("message", self.invoke("render-ping", *notice))

    def test_tally_failure_authorizes_only_the_first_reveal(self):
        run = self.settle_ballots([3, 3, 1, 3, 3, 3])
        action = self.continuation(run, "tally", "reveal")
        with patch.object(uc, "publish_public_result") as publish, patch.object(uc, "emit") as emit, \
                patch("sys.argv", [str(SCRIPT), *action]):
            uc.main()
            publish.assert_called_once()
            self.assertEqual(emit.call_args.args[0]["winner"], "civilian")
        self.assertTrue(self.state()["revealed_at"])
        self.assertEqual(self.invoke(*action, include_session=False)["recovery"], "ignored")
        self.assertEqual(self.invoke("status", *self.notice(run["run_id"]))["recovery"], "ignored")
        self.assertEqual(self.invoke("reveal", ok=False)["error"], "ALREADY_REVEALED")

    def test_cancelled_before_notice_blocks_direct_reveal_and_retry_of_a_staged_upload(self):
        run = self.settle_ballots([3, 3, 1, 3, 3, 3])
        before = self.state()
        self.terminal(run, status="aborted", reason="user_aborted", node_id=None, attempt=None)
        for staged in (False, True):
            with self.subTest(staged=staged), patch.object(uc, "publish_public_result") as publish:
                uc.save_state({**before, **({"public_result": {"staged": True}} if staged else {})})
                if staged:
                    self.assertEqual(self.invoke("publish-result")["recovery"], "cancelled")
                self.assertEqual(self.invoke("reveal")["recovery"], "cancelled")
                publish.assert_not_called()
                self.assertEqual(self.state()["terminal_run"], "cancelled")
                self.assertEqual("public_result" in self.state(), staged)
                self.assertNotIn("revealed_at", self.state())

    def test_reveal_needs_positive_proof_and_rechecks_after_upload(self):
        run = self.settle_ballots([3, 3, 1, 3, 3, 3])
        before = self.state()
        uc.save_state({**before, "settled_run": {**before["settled_run"], "attempt": 7}})
        self.assertEqual(self.invoke("reveal")["recovery"], "unverified")
        uc.save_state(before)
        self.active = None
        receipt = self.runs[run["run_id"]]
        receipt.pop("completed")
        with patch.object(uc, "publish_public_result") as publish:
            for changed in ({}, {"completed": 1}, {"completed": True, "created_by": "foreign"},
                            {"completed": True, "session_id": "foreign"}, {"completed": True, "run_id": "other"}):
                with patch.dict(receipt, changed):
                    self.assertEqual(self.invoke("reveal")["recovery"], "unverified")
                    self.assertEqual(self.state(), before)
            publish.assert_not_called()
        self.active = run["run_id"]
        def cancel_during_upload(_state):
            self.terminal(run, status="aborted", reason="user_aborted")
        with patch.object(uc, "publish_public_result", side_effect=cancel_during_upload):
            self.assertEqual(self.invoke("reveal")["recovery"], "cancelled")
        self.assertNotIn("revealed_at", self.state())
        self.assertEqual(self.state()["settled_run"]["run_id"], run["run_id"])

    def test_cancellation_during_file_lookup_blocks_upload(self):
        run = self.settle_ballots([3, 3, 1, 3, 3, 3])
        self.active = run["run_id"]

        def cancel_after_list(*args):
            if args[1] == "session":
                self.assertEqual(args[2:4], ("file", "list"))
                self.terminal(run, status="aborted", reason="user_aborted")
                return 0, json.dumps({"items": [], "total": 0}), ""
            return self.cli(*args)

        with patch.object(uc, "bcs_cli", side_effect=cancel_after_list):
            result = self.invoke("reveal", ok=False)
        self.assertEqual((result["error"], result["recovery"]), ("REVEAL_BLOCKED", "cancelled"))
        self.assertNotIn("result_file_id", self.state())
        self.assertNotIn("revealed_at", self.state())

    def test_staged_upload_survives_tally_failure_but_not_a_late_notice(self):
        run = self.settle_ballots([3, 3, 1, 3, 3, 3])
        self.active = run["run_id"]
        with patch.object(uc, "publish_public_result", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            self.invoke("reveal")
        self.assertIn("public_result", self.state())
        notice = self.terminal(run, node_id="tally")
        self.assertEqual(self.invoke("status", *notice)["recovery"], "ignored")
        with patch.object(uc, "publish_public_result") as publish, patch.object(uc, "emit") as emit:
            uc.cmd_reveal(argparse.Namespace(session=self.session))
            publish.assert_called_once()
            self.assertEqual(emit.call_args.args[0]["winner"], "civilian")
        self.assertTrue(self.state()["revealed_at"])

    def test_cancelled_tally_cannot_trigger_eulogy_or_reveal(self):
        initial = self.state()
        for command, votes in (("render-ping", [4, 1, 1, 1, 1, 1]), ("reveal", [3, 3, 1, 3, 3, 3])):
            with self.subTest(command=command):
                uc.save_state(initial)
                run = self.settle_ballots(votes)
                notice = self.terminal(run, status="aborted", reason="user_aborted", node_id=None, attempt=None)
                self.assertEqual(self.invoke("status", *notice)["recovery"], "cancelled")
                self.assertEqual(self.invoke(command)["recovery"], "cancelled")
                self.assertEqual(self.invoke(command, *notice)["recovery"], "ignored")
                self.assertNotIn("public_result", self.state())

    def test_settled_notice_requires_authenticated_final_node_and_current_phase(self):
        self.invoke("open-round")
        run = self.state()["current_run"]
        self.submit()
        before = self.state()
        notice = self.terminal(run, node_id="collect")
        for response in ((1, "", "private-query-error"), (0, "invalid json", "")):
            with patch.object(uc, "bcs_cli", return_value=response):
                self.assertEqual(self.invoke("status", *notice)["recovery"], "unverified")
                self.assertEqual(self.state(), before)
        for mismatch in ({"creator_bot_id": "other"}, {"workflow": "谁是卧底 第1轮 PK 发言"},
                         {"session_id": "other"}, {"group_id": "other"}, {"node_id": "speak_1"},
                         {"status": "running"}, {"reason": "human_timeout"},
                         {"reason": "publication_failed", "node_id": None, "attempt": None}):
            notice = self.terminal(run, **{"node_id": "collect", **mismatch})
            self.assertEqual(self.invoke("status", *notice)["recovery"], "unverified")
            self.assertEqual(self.state(), before)
        notice = self.terminal(run, reason="publication_failed", node_id=None, attempt=None,
                               completed_nodes=["collect"])
        forged = self.notice(run["run_id"], sender="human_001")
        self.assertEqual(self.invoke("status", *forged)["recovery"], "ignored")
        self.assertFalse(self.invoke("open-vote", *notice)["submitted"])
        self.assertEqual(self.state(), before)
        action = shlex.split(self.invoke("status", *notice)["next_action"])[2:]
        self.assertFalse(self.invoke("open-vote", *forged)["submitted"])
        self.invoke("open-vote")
        self.assertFalse(self.invoke(*action, include_session=False)["submitted"])
        self.assertEqual(self.posts, 2)

    def test_cancel_after_settlement_never_continues_or_retries(self):
        self.invoke("open-round")
        run = self.state()["current_run"]
        self.submit()
        notice = self.terminal(run, status="aborted", reason="user_aborted", node_id=None, attempt=None)
        self.assertEqual(self.invoke("status", *notice)["recovery"], "cancelled")
        self.assertEqual(self.invoke("status")["recovery"], "cancelled")
        self.assertFalse(self.invoke("open-vote", *notice)["submitted"])
        self.assertFalse(self.invoke("open-round", "--retry", *notice)["submitted"])
        self.assertEqual(self.posts, 1)

    def test_cancel_before_notice_blocks_ordinary_actions_after_settlement(self):
        initial = self.state()
        for command, votes in (("open-vote", ()), ("open-round", [3, 3, 1, 1, 3, 1]),
                               ("render-ping", [4, 1, 1, 1, 1, 1])):
            with self.subTest(command=command):
                uc.save_state(initial)
                self.active = None
                if votes:
                    run = self.settle_ballots(votes)
                else:
                    self.invoke("open-round")
                    run = self.state()["current_run"]
                    self.submit()
                before = self.state()
                posts = self.posts
                # The ordinary wake-up has no notice arguments. Cancellation may
                # reach BCS after status, but before the next command runs.
                self.invoke("status")
                self.terminal(run, status="aborted", reason="user_aborted", node_id=None, attempt=None)
                result = self.invoke(command)
                self.assertEqual(result.get("recovery"), "cancelled")
                self.assertFalse(result.get("submitted"))
                self.assertNotIn("message", result)
                self.assertEqual(self.state(), {**before, "terminal_run": "cancelled"})
                self.assertEqual(self.invoke("status")["recovery"], "cancelled")
                self.assertEqual(self.posts, posts)

    def test_ordinary_echo_requires_the_completed_original_submission(self):
        self.invoke("open-round")
        self.submit()
        before = self.state()
        receipt = self.runs[before["settled_run"]["run_id"]]
        for changed in ({"completed": False}, {"run_id": "other"}, {"created_by": "other"}):
            with self.subTest(changed=changed), patch.dict(receipt, changed):
                self.assertEqual(self.invoke("open-vote")["recovery"], "unverified")
                self.assertEqual(self.state(), before)
                self.assertEqual(self.posts, 1)
        self.assertTrue(self.invoke("open-vote")["submitted"])
        self.assertEqual(self.posts, 2)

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

    def launch_failure(self, status, *, bind=True, prefix="", replace=False, wrong_id=False):
        def fail(flag, service, action, *args):
            if action != "run":
                return self.cli(flag, service, action, *args)
            state = self.state()
            pending = state["pending_submission"]
            receipt = {"error": "forbidden", "message": "secret-submit-error"}
            if bind:
                receipt["rejected_submission_id"] = "another" if wrong_id else pending["submission_id"]
            if replace:
                pending["submission_id"] = "another"
                uc.save_state(state)
            err = f"{prefix}Error: Start session state-machine run failed ({status}): {json.dumps(receipt)}\n"
            return 1, "", err
        return patch.object(uc, "bcs_cli", side_effect=fail)

    def test_proven_rejection_releases_only_this_intent_and_preserves_retry_budget(self):
        initial = self.state()
        for status in ("401 Unauthorized", "403 Forbidden", "409 Conflict", "400 Bad Request"):
            with self.subTest(status=status), self.launch_failure(status):
                self.assertEqual(self.invoke("open-round", ok=False)["error"], "SUBMISSION_REJECTED")
                self.assertEqual(self.state(), initial)
        self.invoke("open-round")
        notice = self.terminal()
        self.assertEqual(self.invoke("status", *notice)["recovery"], "retry")
        before = self.state()
        with self.launch_failure("403 Forbidden"):
            result = self.invoke("open-round", "--retry", *notice, ok=False)
            self.assertEqual(result["error"], "SUBMISSION_REJECTED")
        self.assertEqual(self.state(), before)
        self.assertEqual(self.invoke("open-round", "--retry", *notice)["retry_count"], 1)

    def test_late_rejection_never_removes_newer_intent(self):
        with self.launch_failure("403 Forbidden", replace=True):
            self.assertEqual(self.invoke("open-round")["recovery"], "ignored")
        self.assertEqual(self.state()["pending_submission"]["submission_id"], "another")

    def test_failed_to_exec_is_recoverable_but_cli_timeout_is_not(self):
        import subprocess
        def run(*args):
            return real_cli(*args) if args[2] == "run" else self.cli(*args)
        for exc in (FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired("cli", 90)):
            with patch.object(uc, "bcs_cli", side_effect=run), patch.object(uc.subprocess, "run", side_effect=exc):
                result = self.invoke("open-round", ok=False)
            pending = isinstance(exc, subprocess.TimeoutExpired)
            self.assertEqual(result["error"], "SUBMISSION_PENDING" if pending else "SUBMISSION_REJECTED")
            self.assertEqual("pending_submission" in self.state(), pending)

    def test_unbound_post_admission_or_ambiguous_error_cannot_release_intent(self):
        initial = self.state()
        for status, kwargs in (("403 Forbidden", {"bind": False}), ("400 Bad Request", {"wrong_id": True}),
                               ("500 Internal Server Error", {}),
                               ("403 Forbidden", {"prefix": "private-query-error "})):
            uc.save_state(initial)
            with self.launch_failure(status, **kwargs):
                self.assertEqual(self.invoke("open-round", ok=False)["error"], "SUBMISSION_PENDING")
            self.assertEqual(self.invoke("open-round")["recovery"], "pending")
            self.assertIn("pending_submission", self.state())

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
