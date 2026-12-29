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
        self.lose_response = False
        self.close_fails = False
        self.cli = patch.object(uc, "bcs_cli", side_effect=self.call_cli)
        self.cli.start()
        self.addCleanup(self.cli.stop)

    def metadata(self):
        return {"file_id": "result-file", "file_name": self.result_file,
                "session_id": self.state["session_id"], "status": "Ready",
                "owner": {"actor_kind": "Bot", "actor_id": "referee-1"}}

    def call_cli(self, *args, **kwargs):
        if args[2] == "complete":
            return (1, "", "unavailable") if self.close_fails else (0, '{"status":"completed"}', "")
        action = args[3]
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

    def invoke(self, command, *, session=None, full=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                command(argparse.Namespace(session=session or self.state["session_id"], full=full))
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        return json.loads(out.getvalue())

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
        self.lose_response = True
        self.assertEqual(self.invoke(uc.cmd_reveal)["error"], "RESULT_PUBLISH_FAILED")
        self.assertNotIn("revealed_at", uc.load_state(self.state["session_id"]))
        status = self.invoke(uc.cmd_status)
        self.assertIn("尚未确认发布及揭晓", status["next_action"])
        self.assertNotIn("secret-undercover-word", json.dumps(status))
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
        self.invoke(uc.cmd_reveal)
        self.close_fails = True
        before = uc.load_state(self.state["session_id"])
        self.assertEqual(self.invoke(uc.cmd_finish)["error"], "FINISH_FAILED")
        self.assertEqual(uc.load_state(self.state["session_id"]), before)
        self.close_fails = False
        self.assertTrue(self.invoke(uc.cmd_finish)["completed"])
        self.assertEqual(self.uploads, 1)

    def test_pk_finale_publishes_both_ballots_under_pk_result_identity(self):
        rnd = self.state["rounds"][0]
        rnd.update(tallied=True, votes={"1": {"display": "我投3号", "target": 3}}, counts={"3": 1}, tie=True)
        self.result_file = "undercover-result-v1-r1-pk-a1.json"
        rnd["pk"] = {"order": [2, 3], "speeches": {"2": {"display": "补充描述"}},
                     "votes": {"1": {"display": "我投2号", "target": 2}}, "counts": {"2": 1},
                     "tallied": True, "tie": False, "renders": {"vote": 1}, "result_file": self.result_file}
        uc.save_state(self.state)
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
