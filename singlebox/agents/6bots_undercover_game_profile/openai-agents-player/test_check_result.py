"""Only the current manager's published, byte-decoded result can verify a table."""
import hashlib
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest

from evidence.check_result import REFEREE, check_result


class PublishedResultTest(unittest.TestCase):
    def setUp(self):
        self.sid = "class-table.1:12345678"
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.profile = Path(temp.name)
        identity = self.profile / ".bcs/session.json"
        identity.parent.mkdir()
        identity.write_text('{"bot_uuid":"host"}', encoding="utf-8")
        self.save = self.profile / "undercover-game/class-table.1_12345678.json"
        self.save.parent.mkdir()
        self.state = {"session_id": self.sid, "referee_uuid": "host", "phase": "FINISHED", "round": 1,
                      "words": {"civilian": "词甲", "undercover": "词乙"},
                      "seats": [{"seat": 1, "display": "甲席", "role": "civilian", "word": "词甲"},
                                {"seat": 2, "display": "乙席", "role": "undercover", "word": "词乙"}],
                      "rounds": [{"round": 1, "renders": {"vote": 1}, "result_file": "out.json"}],
                      "result": {"winner": "civilian", "reason": "游戏结束", "round": 1},
                      "result_file_id": "file", "revealed_at": "time"}
        self.public = runpy.run_path(str(REFEREE))["build_public_result"](self.state)
        self.state["public_result"] = self.public.copy()
        self.details = {"id": self.sid, "session_id": self.sid, "status": "completed",
                        "participants": [{"role": "manager", "actor_kind": "bot", "bot_uuid": "host"}]}
        self.file = {"file_name": "out.json", "file_id": "file", "session_id": self.sid,
                     "status": "Ready", "owner": {"actor_kind": "Bot", "actor_id": "host"}}
        self.calls = []

    def cli(self, *args):
        self.calls.append(args)
        if args == ("session", "get", self.sid):
            return self.details
        if args[:3] == ("session", "file", "list"):
            return {"items": [self.file], "total": 1}
        self.assertEqual(args[:8], ("session", "file", "download", "--session", self.sid, "--file-id", "file", "--out"))
        Path(args[-1]).write_text(json.dumps(self.public), encoding="utf-8")
        return {}

    def check(self, *, show=False):
        self.save.write_text(json.dumps(self.state), encoding="utf-8")
        return check_result(self.sid, self.profile, self.cli, include_summary=show)

    def test_both_terminal_states_and_the_owners_download_are_required(self):
        self.assertEqual(self.check(), {"session_suffix": "12345678", "bcs_status": "completed",
                                        "referee_phase": "FINISHED", "round": 1, "result_verified": True,
                                        "status": "verified", "winner": "civilian",
                                        "result_sha256": hashlib.sha256(json.dumps(self.public).encode()).hexdigest()})
        self.public["summary"] = "another table"
        self.assertEqual(self.check()["status"], "published_result_differs")
        self.file["owner"]["actor_id"] = "another referee"
        self.assertEqual(self.check()["status"], "referee_file_not_found")
        self.details["status"] = "running"
        self.assertEqual(self.check()["status"], "waiting_for_both_terminals")

    def test_summary_is_the_original_download_and_only_visible_after_verification(self):
        self.assertEqual(self.check(show=True)["public_summary"], self.public["summary"])
        self.public["summary"] = "different reveal"
        self.assertNotIn("public_summary", self.check(show=True))
        self.details["status"] = "running"
        self.assertNotIn("public_summary", self.check(show=True))

    def test_other_sessions_and_uninitialized_tables_cannot_verify(self):
        receipt = check_result(self.sid, self.profile, self.cli)
        self.assertEqual(receipt["status"], "referee_state_not_found")
        self.assertFalse(receipt["result_verified"])
        self.state["session_id"] = "bcs_grp_other:12345678"
        with self.assertRaises(ValueError):
            self.check()
        self.details["participants"][0]["bot_uuid"] = "other"
        with self.assertRaises(ValueError):
            check_result(self.sid, self.profile, self.cli)
        self.assertTrue(all(call == ("session", "get", self.sid) for call in self.calls))
