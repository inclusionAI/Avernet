from __future__ import annotations

import argparse
import contextlib
import copy
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_undercover_panel as fixtures

uc = fixtures.undercover


class PublicResultTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.UndercoverPanelParamsTest()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.state = self.fixture.state
        self.state.update(pending_ping=None, phase="FINISHED", result={"winner": "civilian", "reason": "卧底已经全部出局"})
        rnd = self.state["rounds"][0]
        rnd.update(renders={"vote": 2}, result_file="undercover-result-v1-r1-a2.json", eliminated=3, tie=False)
        for seat in self.state["seats"]:
            seat["eliminated_round"] = None if seat["alive"] else 1
        uc.save_state(self.state)
        self.remote = None
        self.result_file = "undercover-result-v1-r1-a2.json"
        self.uploads = 0
        self.queries = 0
        self.fail_query = None
        self.completions = 0
        self.lose_response = False
        self.close_fails = False
        self.cancel_after = None
        self.cli = patch.object(uc, "bcs_cli", side_effect=self.call_cli)
        self.cli.start()
        self.addCleanup(self.cli.stop)

    def metadata(self):
        return {"file_id": "result-file", "file_name": self.result_file,
                "session_id": self.state["session_id"], "status": "Ready",
                "owner": {"actor_kind": "Bot", "actor_id": "referee-1"}}

    def track_vote(self, status="running"):
        nonce = "a" * 32
        self.state["recovery"] = {"current": {
            "state": "submitted", "kind": "vote", "run_id": "vote-run",
            "scope": "1:pk:vote" if uc.is_pk(self.state) else "1:regular:vote",
            "attempt": uc.current_stage(self.state)["renders"]["vote"],
            "correlation": {"nonce": nonce},
        }}
        uc.save_state(self.state)
        self.run = {"run_id": "vote-run", "session_id": self.state["session_id"],
                    "group_id": self.state["group_id"], "created_by": self.state["referee_uuid"],
                    "status": status, "client_reference": nonce, "terminal_result": None}

    def call_cli(self, *args, **kwargs):
        if args[2] == "query":
            self.queries += 1
            self.assertEqual(args, ("--json", "collaborate", "query", "--run", "vote-run", "--result"))
            if self.queries == self.fail_query:
                return 1, "", "query unavailable"
            if self.run["status"] == "aborted":
                self.run["terminal_result"] = {"run_id": "vote-run", "status": "aborted",
                                               "schema_version": 1, "reason_category": "user_aborted"}
            return 0, json.dumps(self.run), ""
        if args[2] == "complete":
            self.completions += 1
            return (1, "", "unavailable") if self.close_fails else (0, '{"status":"completed"}', "")
        action = args[3]
        if action == self.cancel_after:
            self.run["status"] = "aborted"
        if action == "list":
            return 0, json.dumps({"items": [self.metadata()] if self.remote else [], "total": int(bool(self.remote))}), ""
        if action == "upload":
            self.uploads += 1
            self.remote = json.loads(Path(args[args.index("--path") + 1]).read_text())
            if self.lose_response:
                self.lose_response = False
                return 1, "", "lost response"
            return 0, json.dumps(self.metadata()), ""
        if action == "download":
            Path(args[args.index("--out") + 1]).write_text(json.dumps(self.remote))
            return 0, "{}", ""
        self.fail(f"unexpected CLI action {action}")

    def invoke(self, command, *, session=None, full=False, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                command(argparse.Namespace(session=session or self.state["session_id"], full=full, **kwargs))
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        return json.loads(out.getvalue())

    def test_bound_tally_withholds_winner_until_successful_reveal(self):
        self.state.update(phase="VOTE_RUNNING", result=None)
        self.state["seats"][2].update(alive=True, eliminated_round=None)
        ballot = json.dumps({"1": "我投3号", "2": "我投3号", "3": "我投1号"})
        for status in ("aborted", "running"):
            with self.subTest(status=status):
                self.track_vote(status)
                tally = self.invoke(uc.cmd_votes_set, json=ballot, stage="regular", round=1, attempt=2)
                self.assertEqual(tally["verdict"], "finished")
                self.assertIsNone(tally["winner"])
                self.assertFalse(tally["win_reason"])
                self.assertEqual(uc.load_state(self.state["session_id"])["result"]["winner"], "civilian")
                reveal = self.invoke(uc.cmd_reveal)
                if status == "aborted":
                    self.assertEqual(reveal["error"], "RECOVERY_STOPPED")
                    self.assertEqual(self.uploads, 0)
                else:
                    self.assertEqual(reveal["winner"], "civilian")
                    self.assertEqual(self.uploads, 1)

    def test_cancel_after_local_win_blocks_reveal_even_before_notification(self):
        self.track_vote("aborted")
        for _ in range(2):
            result = self.invoke(uc.cmd_reveal)
            self.assertEqual(result.get("error"), "RECOVERY_STOPPED")
            self.assertNotIn("words", result)
            self.assertNotIn("winner", result)
        state = uc.load_state(self.state["session_id"])
        self.assertNotIn("public_result", state)
        self.assertNotIn("revealed_at", state)
        self.assertEqual(self.invoke(uc.cmd_publish_result)["error"], "RECOVERY_STOPPED")
        self.assertEqual(self.invoke(uc.cmd_finish)["error"], "RECOVERY_STOPPED")
        self.assertEqual(self.completions, 0)
        self.assertEqual(self.uploads, 0)
        status = self.invoke(uc.cmd_status, full=True)
        self.assertEqual(status["run_result_action"]["action"], "stopped")
        self.assertNotIn("command", status)
        self.assertIsNone(status["result"])
        self.assertEqual(self.queries, 1)

    def test_cancel_blocks_staged_publication_and_overrides_retry_guidance(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        self.track_vote("aborted")
        status = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(status["run_result_action"]["action"], "stopped")
        self.assertNotIn("重试 reveal", status["next_action"])
        for command in (uc.cmd_publish_result, uc.cmd_reveal):
            self.assertEqual(self.invoke(command)["error"], "RECOVERY_STOPPED")
        self.assertNotIn("重试 reveal", self.invoke(uc.cmd_status)["next_action"])
        self.assertEqual(self.uploads, 0)
        self.assertNotIn("revealed_at", uc.load_state(self.state["session_id"]))

    def test_read_only_status_does_not_suggest_revealing_after_an_explicit_stop(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        self.track_vote("aborted")
        path = uc.state_path(self.state["session_id"])
        before = path.read_bytes()
        explicit = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(explicit["run_result_action"]["action"], "stopped")
        self.assertEqual(explicit["next_action"], explicit["run_result_action"]["message"])
        self.assertNotIn("command", explicit)
        ordinary = self.invoke(uc.cmd_status, full=True)
        self.assertEqual(self.queries, 1)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("重试 reveal", ordinary["next_action"])
        self.assertIn("核验", ordinary["next_action"])
        self.assertNotIn("command", ordinary)
        self.assertIsNone(ordinary["run_result_action"])
        self.assertIsNone(ordinary["result"])

    def test_standalone_publication_rechecks_cancellation_after_upload_or_reuse(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        for action in ("upload", "download"):
            with self.subTest(action=action):
                self.uploads = 0
                self.track_vote()
                self.cancel_after = action
                self.remote = self.state["public_result"] if action == "download" else None
                result = self.invoke(uc.cmd_publish_result)
                self.assertEqual(result.get("error"), "RECOVERY_STOPPED")
                self.assertNotIn("published", result)
                saved = uc.load_state(self.state["session_id"])
                self.assertEqual(saved["result_file_id"], "result-file")
                self.assertEqual(saved["recovery"]["stopped"]["reason"], "user_aborted")
                self.assertNotIn("revealed_at", saved)
                for command in (uc.cmd_publish_result, uc.cmd_reveal, uc.cmd_finish):
                    self.assertEqual(self.invoke(command)["error"], "RECOVERY_STOPPED")
                self.assertEqual(self.completions, 0)
                self.assertEqual(self.uploads, int(action == "upload"))

    def test_submitted_vote_requires_the_original_client_reference(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        for marker in (None, "b" * 32):
            for command in (uc.cmd_reveal, uc.cmd_publish_result, uc.cmd_status):
                with self.subTest(marker=marker, command=command):
                    self.track_vote("completed")
                    self.run["client_reference"] = marker
                    result = self.invoke(command, failed_run="vote-run")
                    self.assertEqual(result.get("error"), "SUBMISSION_UNCERTAIN")
                    self.assertNotIn("words", result)
                    self.assertNotIn("winner", result)
                    self.assertEqual(uc.load_state(self.state["session_id"]), self.state)
        self.assertEqual(self.uploads, 0)

    def test_query_failure_does_not_permanently_stop_publication(self):
        self.track_vote()
        with patch.object(uc, "bcs_cli", return_value=(1, "private diagnostic", "")):
            result = self.invoke(uc.cmd_reveal)
        self.assertEqual(result.get("error"), "RUN_FACTS_UNAVAILABLE")
        self.assertNotIn("private diagnostic", json.dumps(result))
        self.assertEqual(uc.load_state(self.state["session_id"]), self.state)
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual((self.uploads, self.queries), (1, 3))

    def test_query_failure_after_upload_preserves_file_for_retry(self):
        self.track_vote()
        self.fail_query = 3
        output = self.invoke(uc.cmd_reveal)
        self.assertEqual(output.get("error"), "RUN_FACTS_UNAVAILABLE")
        self.assertTrue({"winner", "words", "seats", "finale_header"}.isdisjoint(output))
        saved = uc.load_state(self.state["session_id"])
        self.assertEqual(saved["result_file_id"], "result-file")
        self.assertNotIn("stopped", saved["recovery"])
        self.assertNotIn("revealed_at", saved)
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "ALREADY_REVEALED")
        self.assertEqual(self.uploads, 1)

    def test_explicit_status_does_not_recommend_a_stale_or_inconsistent_ballot(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        self.track_vote("completed")
        self.run["terminal_result"] = {"status": "aborted"}
        result = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(result.get("error"), "RUN_RESULT_UNAVAILABLE")
        self.run["terminal_result"] = None
        self.state["recovery"]["current"]["attempt"] = 1
        uc.save_state(self.state)
        result = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(result.get("error"), "SUBMISSION_UNCERTAIN")
        self.assertEqual(uc.load_state(self.state["session_id"]), self.state)

    def test_explicit_status_does_not_loop_or_retry_an_unconfirmed_submission(self):
        self.track_vote()
        running = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(running["run_result_action"]["action"], "wait")
        self.assertNotIn("--failed-run", running["next_action"])
        self.run.update(status="failed", terminal_result={
            "run_id": "vote-run", "status": "failed", "schema_version": 1, "reason_category": "node_failed"})
        unstaged = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertNotIn("--failed-run", unstaged["next_action"])
        self.assertNotIn("重试 reveal", unstaged["next_action"])
        self.state["public_result"] = uc.build_public_result(self.state)
        current = self.state["recovery"]["current"]
        current.update(state="uncertain", run_id=None)
        uc.save_state(self.state)
        status = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(status["run_result_action"]["action"], "uncertain")
        self.assertNotIn("重试 reveal", status["next_action"])
        self.assertNotIn("command", status)
        self.run["status"] = "aborted"
        status = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(status["run_result_action"]["action"], "stopped")
        self.assertEqual(uc.load_state(self.state["session_id"]), self.state)
        current["correlation"] = None
        uc.save_state(self.state)
        self.assertEqual(self.invoke(uc.cmd_status, failed_run="vote-run")["error"], "SUBMISSION_UNCERTAIN")

    def test_malformed_summary_is_not_a_scope_cancellation(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        self.track_vote("failed")
        summary = {"run_id": "vote-run", "status": "failed", "schema_version": 1}
        for change in ({}, {"reason_category": "unknown"},
                       {"schema_version": True, "reason_category": "node_failed"},
                       {"run_id": "another-run", "reason_category": "node_failed"}):
            with self.subTest(change=change):
                self.run["terminal_result"] = {**summary, **change}
                self.assertEqual(self.invoke(uc.cmd_reveal).get("error"), "RUN_RESULT_UNAVAILABLE")
                self.assertEqual(uc.load_state(self.state["session_id"]), self.state)
        self.run["terminal_result"] = {**summary, "reason_category": None}
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RECOVERY_STOPPED")
        saved = uc.load_state(self.state["session_id"])
        self.assertEqual(saved["recovery"]["stopped"]["reason"], "scope_invalid")
        self.assertEqual(self.uploads, 0)

    def test_invalid_abort_reason_does_not_enter_public_status(self):
        self.track_vote("aborted")
        self.run["terminal_result"] = {"run_id": "vote-run", "status": "aborted",
                                       "schema_version": 1, "reason_category": {"diagnostic": "private"}}
        with patch.object(uc, "bcs_cli", return_value=(0, json.dumps(self.run), "")):
            self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RUN_RESULT_UNAVAILABLE")
        self.assertEqual(uc.load_state(self.state["session_id"]), self.state)
        self.assertNotIn("private", json.dumps(self.invoke(uc.cmd_status)))

    def test_cancel_during_remote_lookup_or_upload_stops_further_disclosure(self):
        for action, uploads in (("list", 0), ("upload", 1)):
            with self.subTest(action=action):
                self.track_vote()
                self.cancel_after = action
                result = self.invoke(uc.cmd_reveal)
                self.assertEqual(result["error"], "RECOVERY_STOPPED")
                self.assertNotIn("words", result)
                self.assertEqual(self.uploads, uploads)
                state = uc.load_state(self.state["session_id"])
                self.assertEqual(state["recovery"]["stopped"]["reason"], "user_aborted")
                self.assertNotIn("revealed_at", state)

    def test_mismatched_run_facts_do_not_authorize_publication(self):
        for field in ("created_by", "session_id", "group_id", "run_id"):
            with self.subTest(field=field):
                self.track_vote()
                self.run[field] = "another"
                self.assertEqual(self.invoke(uc.cmd_reveal).get("error"), "RUN_FACTS_UNAVAILABLE")
        self.assertEqual(self.uploads, 0)

    def test_unconfirmed_or_stale_vote_cannot_authorize_reveal(self):
        for change in ({"state": "uncertain", "run_id": None}, {"scope": "1:pk:vote"}, {"attempt": 1},
                       {"scope": "2:regular:vote"}, {"state": "submitted", "run_id": None},
                       {"kind": "speak"}, {"correlation": {}}, {"correlation": None}):
            with self.subTest(change=change):
                self.track_vote()
                self.state["recovery"]["current"].update(change)
                uc.save_state(self.state)
                self.assertEqual(self.invoke(uc.cmd_reveal).get("error"), "SUBMISSION_UNCERTAIN")
        self.assertEqual(self.uploads, 0)

    def test_damaged_tracking_is_not_an_offline_game(self):
        for saved in (None, {}, {"current": None}, {"current": "invalid"}):
            with self.subTest(saved=saved):
                self.state["recovery"] = saved
                uc.save_state(self.state)
                path = uc.state_path(self.state["session_id"])
                before = path.read_bytes()
                self.assertEqual(self.invoke(uc.cmd_reveal).get("error"), "SUBMISSION_UNCERTAIN")
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual((self.uploads, self.queries), (0, 0))

    def test_only_verified_non_cancel_failure_can_resume_staged_result(self):
        self.state["public_result"] = uc.build_public_result(self.state)
        self.track_vote("failed")
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RUN_RESULT_UNAVAILABLE")
        self.assertEqual(self.uploads, 0)
        self.run["terminal_result"] = {"run_id": "vote-run", "status": "failed",
                                       "schema_version": 1, "reason_category": "node_failed"}
        status = self.invoke(uc.cmd_status, failed_run="vote-run")
        self.assertEqual(status["run_result_action"]["action"], "follow-status")
        self.assertIn("重试 reveal", status["next_action"])
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.uploads, 1)

    def test_reveal_publishes_fact_result_and_finish_does_not_upload_again(self):
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.remote["gameSessionId"], self.state["session_id"])
        self.assertEqual(self.remote["hostActorId"], "referee-1")
        self.assertEqual(self.remote["attempt"], 2)
        self.assertEqual(self.remote["winner"], "civilian")
        self.assertIn("secret-undercover-word", self.remote["summary"])
        self.assertNotIn("private raw", json.dumps(self.remote))
        self.assertNotIn("raw vote", json.dumps(self.remote))
        self.assertTrue(self.invoke(uc.cmd_finish)["completed"])
        self.assertTrue(self.invoke(uc.cmd_publish_result)["published"])
        self.assertEqual(self.uploads, 1)
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "ALREADY_REVEALED")

    def test_lost_response_reconciles_remote_file_before_retry(self):
        self.track_vote()
        self.lose_response = True
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RESULT_PUBLISH_FAILED")
        self.assertNotIn("revealed_at", uc.load_state(self.state["session_id"]))
        status = self.invoke(uc.cmd_status)
        self.assertIn("尚未确认发布及揭晓", status["next_action"])
        self.assertNotIn("secret-undercover-word", json.dumps(status))
        self.run["status"] = "completed"
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.uploads, 1)

    def test_unconfirmed_result_stays_out_of_status_and_retry_receipts(self):
        self.lose_response = True
        failure = self.invoke(uc.cmd_reveal)
        self.assertEqual(failure["error"], "RESULT_PUBLISH_FAILED")
        cached = uc.load_state(self.state["session_id"])["public_result"]
        self.assertIn("secret-undercover-word", cached["summary"])

        compact = self.invoke(uc.cmd_status)
        full = self.invoke(uc.cmd_status, full=True)
        self.assertEqual(compact["phase"], "FINISHED")
        self.assertEqual(full["round_no"], self.state["round"])
        receipt = self.invoke(uc.cmd_publish_result)
        self.assertTrue(receipt["published"])
        self.assertEqual(self.uploads, 1)
        self.assertNotIn("revealed_at", uc.load_state(self.state["session_id"]))
        for response in (failure, compact, full, receipt):
            serialized = json.dumps(response)
            for private in ("public_result", *self.state["words"].values(), "private raw", "raw vote"):
                self.assertNotIn(private, serialized)

    def test_colliding_session_filename_cannot_expose_or_publish_previous_result(self):
        self.lose_response = True
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RESULT_PUBLISH_FAILED")
        first = self.state["session_id"]
        other = first.replace(":", "_")
        self.assertNotEqual(first, other)
        # The two IDs currently resolve to the same sanitized filename.
        path = uc.state_path(first)
        self.assertEqual(path, uc.state_path(other))
        original = path.read_bytes()
        with patch.object(uc, "bcs_cli", return_value=(1, "", "")) as cli:
            for command in (uc.cmd_status, uc.cmd_reveal, uc.cmd_publish_result, uc.cmd_finish):
                with self.subTest(command=command):
                    response = self.invoke(command, session=other, full=True)
                    self.assertEqual(response.get("error"), "STATE_SESSION_MISMATCH")
                    for word in self.state["words"].values():
                        self.assertNotIn(word, json.dumps(response))
                    self.assertEqual(path.read_bytes(), original)
            cli.assert_not_called()

    def test_fresh_session_status_does_not_resume_previous_reveal(self):
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        fresh = "group-game:session-2"
        with patch.object(uc, "bcs_cli") as cli:
            status = self.invoke(uc.cmd_status, session=fresh, full=True)
            cli.assert_not_called()
        self.assertEqual(status["phase"], "NO_GAME")
        self.assertIn(fresh, status["command"])
        self.assertFalse(uc.state_path(fresh).exists())
        for stale in (self.state["session_id"], "winner", *self.state["words"].values()):
            self.assertNotIn(stale, json.dumps(status))

    def test_same_group_rematch_ignores_previous_session_file_after_seat_change(self):
        # Both games finish on the same round and attempt, with the same host.
        first = self.state["session_id"]
        rematch = copy.deepcopy(self.state)
        self.invoke(uc.cmd_reveal)
        previous = uc.load_state(first)
        old_file = self.metadata()
        rematch.update(session_id="group-game:session-2", human_actor_id="human-2")
        human, bot, eliminated = rematch["seats"]
        human.update(seat=2, display="new-player", word="new-word")
        bot.update(seat=1, binding="seat1", word="new-word")
        rematch["seats"] = [bot, human, eliminated]
        rematch["words"]["civilian"] = "new-word"
        self.state = rematch
        uc.save_state(rematch)

        def rematch_cli(*args, **kwargs):
            self.assertEqual(args[args.index("--session") + 1], self.state["session_id"])
            if args[3] == "list":
                return 0, json.dumps({"items": [old_file], "total": 1}), ""
            self.assertEqual(args[3], "upload")
            self.call_cli(*args, **kwargs)
            return 0, json.dumps({**self.metadata(), "file_id": "new-file"}), ""

        with patch.object(uc, "bcs_cli", side_effect=rematch_cli):
            self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.uploads, 2)
        self.assertEqual(self.remote["gameSessionId"], self.state["session_id"])
        self.assertIn("2号 new-player", self.remote["summary"])
        self.assertNotIn("secret-civilian-word", self.remote["summary"])
        self.assertEqual(uc.load_state(self.state["session_id"])["result_file_id"], "new-file")
        self.assertEqual(uc.load_state(first), previous)

    def test_foreign_upload_receipt_does_not_reveal_or_duplicate_on_retry(self):
        original = self.metadata()
        stale = {**original, "session_id": "group-game:previous"}
        with patch.object(self, "metadata", return_value=stale):
            failure = self.invoke(uc.cmd_reveal)
        self.assertEqual(failure.get("error"), "RESULT_PUBLISH_FAILED")
        self.assertNotIn("secret-undercover-word", json.dumps(failure))
        saved = uc.load_state(self.state["session_id"])
        self.assertNotIn("result_file_id", saved)
        self.assertNotIn("revealed_at", saved)
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.uploads, 1)

    def test_matching_metadata_cannot_validate_another_sessions_result(self):
        self.remote = {**uc.build_public_result(self.state), "gameSessionId": "group-game:previous"}
        self.assertEqual(self.invoke(uc.cmd_reveal).get("error"), "RESULT_PUBLISH_FAILED")
        self.assertEqual(self.uploads, 0)
        saved = uc.load_state(self.state["session_id"])
        self.assertNotIn("result_file_id", saved)
        self.assertNotIn("revealed_at", saved)

    def test_conflicting_result_is_not_overwritten(self):
        self.remote = {"winner": "undercover"}
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RESULT_PUBLISH_FAILED")
        self.assertEqual(self.uploads, 0)
        self.assertNotIn("revealed_at", uc.load_state(self.state["session_id"]))

    def test_game_and_reveal_are_required_before_publication(self):
        self.assertEqual(self.invoke(uc.cmd_publish_result)["error"], "NOT_REVEALED")
        self.state["phase"] = "VOTE_RUNNING"
        uc.save_state(self.state)
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "NOT_FINISHED")
        self.assertEqual(self.uploads, 0)

    def test_close_failure_preserves_public_result(self):
        self.track_vote()
        self.invoke(uc.cmd_reveal)
        self.close_fails = True
        before = uc.load_state(self.state["session_id"])
        self.assertEqual(self.invoke(uc.cmd_finish)["error"], "FINISH_FAILED")
        self.assertEqual(uc.load_state(self.state["session_id"]), before)
        self.close_fails = False
        self.assertTrue(self.invoke(uc.cmd_finish)["completed"])
        self.assertEqual(self.uploads, 1)
        self.assertEqual(self.queries, 3)

    def prepare_pk_finale(self):
        rnd = self.state["rounds"][0]
        rnd.update(tallied=True, votes={"1": {"display": "我投3号", "target": 3}}, counts={"3": 1}, tie=True)
        self.result_file = "undercover-result-v1-r1-pk-a1.json"
        rnd["pk"] = {"order": [2, 3], "speeches": {"2": {"display": "补充描述"}},
                     "votes": {"1": {"display": "我投2号", "target": 2}}, "counts": {"2": 1},
                     "tallied": True, "tie": False, "renders": {"vote": 1}, "result_file": self.result_file}

    def test_pk_lost_upload_response_does_not_repeat_publication(self):
        self.prepare_pk_finale()
        self.track_vote()
        self.lose_response = True
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RESULT_PUBLISH_FAILED")
        self.run["status"] = "completed"
        self.assertTrue(self.invoke(uc.cmd_publish_result)["published"])
        self.assertEqual(self.invoke(uc.cmd_reveal)["winner"], "civilian")
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "ALREADY_REVEALED")
        self.assertEqual(self.uploads, 1)

    def test_pk_finale_publishes_both_ballots_under_pk_result_identity(self):
        self.prepare_pk_finale()
        self.track_vote()
        result = self.invoke(uc.cmd_reveal)
        self.assertEqual(result["rounds"][0]["pk"]["votes"], {"1": 2})
        self.assertEqual((self.remote["stage"], self.remote["attempt"]), ("pk", 1))
        self.assertIn("常规投票", self.remote["summary"])
        self.assertIn("PK 投票", self.remote["summary"])
        self.assertIn("我投3号", self.remote["summary"])
        self.assertIn("我投2号", self.remote["summary"])
        self.assertTrue(self.invoke(uc.cmd_finish)["completed"])


if __name__ == "__main__":
    unittest.main()
