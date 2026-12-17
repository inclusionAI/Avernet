"""Bounded automatic/manual retry guard for one StateMachine stage."""
import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts" / "undercover.py"
spec = importlib.util.spec_from_file_location("undercover_retry_limit", SCRIPT)
assert spec and spec.loader
uc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(uc)

FIXTURE = Path(__file__).parent / "fixtures" / "flow_baseline.json"


class RetryLimitTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"BOT_DATA_DIR": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.state = json.loads(FIXTURE.read_text())[0]["state"]
        self.session = self.state["session_id"]

    def run_command(self, call):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                call()
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        return json.loads(out.getvalue())

    def test_speak_retry_stops_after_two_reopens(self):
        self.state.update(phase="SPEAK_RUNNING", pending_ping=None)
        self.state["rounds"][-1].setdefault("renders", {})["speak"] = 3
        uc.save_state(self.state)
        payload = self.run_command(lambda: uc.prepare_speak_run(self.session, True))
        self.assertEqual(payload["error"], "RETRY_LIMIT")

    def test_vote_retry_stops_after_two_reopens(self):
        self.state.update(phase="VOTE_RUNNING", pending_ping=None)
        self.state["rounds"][-1].setdefault("renders", {})["vote"] = 3
        uc.save_state(self.state)
        payload = self.run_command(lambda: uc.prepare_vote_run(self.session, True))
        self.assertEqual(payload["error"], "RETRY_LIMIT")

    def test_speak_retry_reopens_same_stage_twice_before_limit(self):
        self.state.update(phase="SPEAK_RUNNING", pending_ping=None)
        self.state["rounds"][-1].setdefault("renders", {})["speak"] = 1
        uc.save_state(self.state)
        first = uc.prepare_speak_run(self.session, True)
        second = uc.prepare_speak_run(self.session, True)
        self.assertEqual((first["round"], first["attempt"], first["phase"]), (self.state["round"], 2, "SPEAK_RUNNING"))
        self.assertEqual((second["round"], second["attempt"], second["phase"]), (self.state["round"], 3, "SPEAK_RUNNING"))
        payload = self.run_command(lambda: uc.prepare_speak_run(self.session, True))
        self.assertEqual(payload["error"], "RETRY_LIMIT")


if __name__ == "__main__":
    unittest.main()
