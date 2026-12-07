import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import practice_join as practice


class PracticeJoinTests(unittest.TestCase):
    def test_restores_original_seat_on_interruption_and_worker_failure(self):
        for failure in (KeyboardInterrupt(), RuntimeError("worker failed")):
            with self.subTest(failure=type(failure).__name__):
                actions = []
                with patch.object(practice, "port_open", side_effect=[True, False, True]):
                    with self.assertRaises(type(failure)):
                        with practice.temporary_seat(actions.append, 30821):
                            raise failure
                self.assertEqual(actions, ["stop", "start"])

    def test_unavailable_seat_and_unrelated_listener_are_not_started(self):
        for observed, expected in (([False], []), ([True, True, True, True], ["stop"])):
            with self.subTest(observed=observed):
                actions = []
                with patch.object(practice, "port_open", side_effect=observed):
                    with self.assertRaises(RuntimeError):
                        with practice.temporary_seat(actions.append, 30821):
                            self.fail("Seat was not free")
                self.assertEqual(actions, expected)

    def test_new_listener_during_practice_must_be_checked_by_singlebox(self):
        actions = []
        def switch(action):
            actions.append(action)
            if action == "start":
                raise RuntimeError("port already in use")

        with patch.object(practice, "port_open", side_effect=[True, False, True, True]):
            with self.assertRaisesRegex(RuntimeError, "already in use"):
                with practice.temporary_seat(switch, 30821):
                    pass
        self.assertEqual(actions, ["stop", "start"])

    def test_restores_when_singlebox_stops_the_listener_and_exits_with_error(self):
        actions = []
        def switch(action):
            actions.append(action)
            if action == "stop":
                raise RuntimeError("partial stop")

        with patch.object(practice, "port_open", side_effect=[True, False, True]):
            with self.assertRaisesRegex(RuntimeError, "partial stop"):
                with practice.temporary_seat(switch, 30821):
                    self.fail("Partial stop proceeded")
        self.assertEqual(actions, ["stop", "start"])

    def test_stale_or_other_identity_handshake_cannot_admit_exercise(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "worker.log"
            stale = {"event": "connected", "protocol_version": 3, "bot_id": "xiaoman"}
            log.write_text(json.dumps(stale) + "\n", encoding="utf-8")
            command = [sys.executable, "-c",
                       "print(" + repr(json.dumps({**stale, "bot_id": "another"})) + ", flush=True)"]
            with self.assertRaises(RuntimeError):
                with practice.connected_worker(command, "xiaoman", log):
                    self.fail("Only a new matching handshake admits the exercise")
            self.assertIn("another", log.read_text(encoding="utf-8"))

    def test_live_worker_exits_before_the_seat_is_restored(self):
        with tempfile.TemporaryDirectory() as folder:
            log = Path(folder) / "worker.log"
            command = [sys.executable, "-u", "-c", "import time; print(" +
                       repr(json.dumps({"event": "connected", "protocol_version": 3, "bot_id": "xiaoman"})) +
                       "); time.sleep(30)"]
            with practice.connected_worker(command, "xiaoman", log) as worker:
                self.assertIsNone(worker.poll())
            self.assertIsNotNone(worker.poll())

    @unittest.skipUnless(os.name == "posix", "Singlebox runs in a POSIX shell")
    def test_separate_process_cannot_take_an_already_locked_table(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            with practice.practice_lock(path):
                code = ("from pathlib import Path; from practice_join import practice_lock; "
                        "guard = practice_lock(Path(" + repr(str(path)) + ")); guard.__enter__()")
                result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent,
                                        capture_output=True)
                self.assertNotEqual(result.returncode, 0)
            with practice.practice_lock(path):
                pass
