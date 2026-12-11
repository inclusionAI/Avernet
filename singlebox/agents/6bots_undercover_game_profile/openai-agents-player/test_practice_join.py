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
    def test_table_model_uses_the_selected_provider_and_all_of_its_model_id(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "openclaw.json"
            profile = {
                "agents": {"defaults": {"model": {"primary": "other/model"}},
                           "list": [{"id": "main", "model": "class/org/player"}]},
                "models": {"providers": {"class": {"baseUrl": "https://table.example/v1",
                           "api": "openai-responses", "models": [{"id": "org/player", "api": "openai-completions"}],
                           "apiKey": {"source": "env", "provider": "default", "id": "TABLE_KEY"}}}},
            }
            path.write_text(json.dumps(profile), encoding="utf-8")
            settings = practice.table_model_settings(path, {"TABLE_KEY": "fixture", "OPENAI_API_KEY": "unrelated"})
            self.assertEqual(settings, {"OPENAI_MODEL": "org/player", "OPENAI_MODEL_API": "chat-completions",
                                        "OPENAI_BASE_URL": "https://table.example/v1", "OPENAI_API_KEY": "fixture"})
            with self.assertRaises(ValueError):
                practice.table_model_settings(path, {"OPENAI_API_KEY": "unrelated"})
            profile["models"]["providers"]["class"]["apiKey"] = {"source": "exec", "id": "unavailable"}
            path.write_text(json.dumps(profile), encoding="utf-8")
            with self.assertRaises(ValueError):
                practice.table_model_settings(path, {})

    def test_native_ollama_uses_the_same_server_without_an_ambient_sdk_key(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "openclaw.json"
            provider = {"api": "ollama", "baseUrl": "http://127.0.0.1:11434", "models": [{"id": "local"}]}
            config = {"agents": {"defaults": {"model": "local/local", "thinkingDefault": "off"}},
                      "models": {"providers": {"local": provider}}}
            for suffix in ("", "/v1/"):
                provider["baseUrl"] = "http://127.0.0.1:11434" + suffix
                path.write_text(json.dumps(config), encoding="utf-8")
                env = practice.table_model_settings(path, {"OPENAI_API_KEY": "unrelated"})
                self.assertEqual(env["OPENAI_BASE_URL"], "http://127.0.0.1:11434/v1")
                self.assertEqual(env["OPENAI_API_KEY"], "ollama")
                self.assertEqual((env["OPENAI_SPEECH_REASONING"], env["OPENAI_VOTE_REASONING"]), ("none", "none"))

    def test_play_mode_owns_one_worker_and_restores_after_it_exits(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cli = root / "singlebox/singlebox.sh"
            cli.parent.mkdir()
            cli.touch()
            runtime = root / ".standalone-openclaw"
            profile = runtime / "profiles/undercover-player-xiaoman/.bcs/session.json"
            profile.parent.mkdir(parents=True)
            profile.write_text('{"bot_uuid":"xiaoman"}', encoding="utf-8")
            mixed = runtime / "undercover-openai-agents"
            seat = mixed / "xiaoman-only"
            seat.mkdir(parents=True)
            (seat / "bots.json").write_text('{"port_start":30821}', encoding="utf-8")
            worker_env = {"OPENAI_MODEL": "same-table-model"}
            with (patch.object(practice.Path, "cwd", return_value=root),
                  patch.object(practice, "prepare"),
                  patch.object(practice, "port_open", side_effect=[True, False, True]),
                  patch.object(practice, "table_model_settings", return_value=worker_env),
                  patch.object(practice.subprocess, "check_output") as bcs,
                  patch.object(practice.subprocess, "run") as run,
                  patch.object(practice, "connected_worker") as worker):
                worker.return_value.__enter__.return_value.wait.return_value = 9
                with self.assertRaisesRegex(RuntimeError, "exit 9"):
                    practice.practice(None, runtime, "bcs-cli", table_model=True)
                bcs.assert_not_called()
                calls = [c.args[0] for c in run.call_args_list]
                self.assertEqual([a[1] for a in calls if a[0] == cli], ["stop", "start"])
                restart = next(c for c in run.call_args_list if c.args[0][:2] == [cli, "start"])
                self.assertEqual(restart.kwargs["env"]["OPENCLAW_MODEL_CONFIG_SOURCE"],
                                 str(profile.parents[1] / "openclaw.json"))
                self.assertEqual(restart.kwargs["env"]["SINGLEBOX_MODEL_CONFIG_PREPARED"], "1")
                check = next(c for c in run.call_args_list if "--check-model" in c.args[0])
                self.assertEqual(check.kwargs["env"]["OPENAI_MODEL"], "same-table-model")
                self.assertEqual(worker.call_args.kwargs["env"], check.kwargs["env"])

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
