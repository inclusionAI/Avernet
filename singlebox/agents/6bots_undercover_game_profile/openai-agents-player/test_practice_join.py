from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import practice_join as practice


class PracticeJoinTests(unittest.TestCase):
    def test_bailian_key_resolves_only_a_whole_profile_placeholder_once(self):
        self.table()
        path = self.profile / "openclaw.json"
        provider = {"api": "openai-completions", "baseUrl": "https://table.example/compatible-mode/v1",
                    "apiKey": "${BAILIAN_API_KEY}"}
        config = {"agents": {"defaults": {"model": {"primary": "bailian/test"}}},
                  "models": {"providers": {"bailian": provider}}}
        path.write_text(json.dumps(config), encoding="utf-8")
        env = {"OPENAI_API_KEY": "unrelated"}
        for value in (None, "", "  ", "${OPENAI_API_KEY}"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "credential"):
                practice.table_model_settings(path, dict(env, BAILIAN_API_KEY=value) if value is not None else env)
        env["BAILIAN_API_KEY"] = "fixture"
        self.assertEqual(practice.table_model_settings(path, env)["OPENAI_API_KEY"], "fixture")
        provider["apiKey"] = "${BAILIAN_API_KEY}-suffix"
        path.write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "credential"):
            practice.table_model_settings(path, env)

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

    @unittest.skipUnless(os.name == "posix", "The Singlebox entry point uses Bash")
    def test_new_terminal_loads_manual_file_and_resolves_its_named_alias(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            example = root / "singlebox/agents/table/player"
            example.mkdir(parents=True)
            source = Path(practice.__file__).parent
            wrapper = example / "join_table.sh"
            wrapper.write_bytes((source / wrapper.name).read_bytes())
            # A subprocess uses the actual resolver but returns only nonsecret checks.
            probe = example / "practice_join.py"
            probe.write_text(
                "import json, os, sys\nfrom pathlib import Path\nsys.path.insert(0, " + repr(str(source)) + ")\n"
                "from practice_join import table_model_settings, restart_environment\n"
                "cfg = Path('profile.json')\nm = table_model_settings(cfg, os.environ)\n"
                "r = restart_environment(os.environ, cfg, Path('mixed'))\n"
                "print(json.dumps([sys.argv[1:], m['OPENAI_API_KEY'] == 'fixture', m['OPENAI_MODEL_API'], "
                "r['SINGLEBOX_MODEL_CONFIG_PREPARED'], r.get('SINGLEBOX_MODEL_CONFIG_FILE')]))\n",
                encoding="utf-8")
            ref = {"source": "env", "provider": "default", "id": "OPENCLAW_OPENAI_API_KEY"}
            provider = {"baseUrl": "http://localhost:9000/v1", "api": "openai-completions", "apiKey": ref}
            cfg = {"models": {"providers": {"openai-compatible": provider}},
                   "agents": {"defaults": {"model": {"primary": "openai-compatible/class"}}}}
            (root / "profile.json").write_text(json.dumps(cfg), encoding="utf-8")
            for setting, prepared, model_file in (("fixture", "1", None),
                                                  ("OPENAI_API_KEY", "0", "mixed/manual-model.json")):
                with self.subTest(setting=setting):
                    (root / "singlebox/.env.local").write_text(
                        f"OPENCLAW_OPENAI_API_KEY={setting}\nOPENAI_API_KEY=fixture\n"
                        "OPENCLAW_OPENAI_BASE_URL=http://localhost:9000/v1\nOPENCLAW_OPENAI_MODEL_ID=class\n",
                        encoding="utf-8")
                    result = subprocess.run(["bash", wrapper, "--play"], cwd=example, env={"PATH": os.defpath},
                                            capture_output=True, text=True, check=True)
                    self.assertEqual(json.loads(result.stdout), [["--table-model", "--play"], True,
                                                                 "chat-completions", prepared, model_file])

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

    def test_manual_loopback_ollama_inherits_off_without_sending_the_table_key_to_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "openclaw.json"
            provider = {"api": "openai-completions", "baseUrl": "http://127.0.0.1:11434/v1", "apiKey": "fixture"}
            profile = {"agents": {"defaults": {"model": "table/local", "thinkingDefault": "off"}},
                       "models": {"providers": {"table": provider}}}
            path.write_text(json.dumps(profile), encoding="utf-8")
            with patch("evidence.check_exclusive.HTTPConnection") as client:
                response = client.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'{"model_info":{},"capabilities":["completion","thinking"]}'
                env = practice.table_model_settings(path, {"OPENAI_VOTE_REASONING": "auto"})
                self.assertEqual((env["OPENAI_SPEECH_REASONING"], env["OPENAI_VOTE_REASONING"]), ("none", "auto"))
                client.return_value.request.assert_called_once_with(
                    "POST", "/api/show", body=json.dumps({"model": "local"}), headers={"Content-Type": "application/json"})
                response.read.return_value = b'{"model_info":{},"capabilities":1}'
                self.assertNotIn("OPENAI_SPEECH_REASONING", practice.table_model_settings(path, {}))
                response.status = 404
                self.assertNotIn("OPENAI_SPEECH_REASONING", practice.table_model_settings(path, {}))
                provider["baseUrl"] = "https://table.example/v1"
                path.write_text(json.dumps(profile), encoding="utf-8")
                with patch("evidence.check_exclusive.HTTPSConnection") as remote:
                    self.assertNotIn("OPENAI_SPEECH_REASONING", practice.table_model_settings(path, {}))
                    remote.assert_not_called()

    def table(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.singlebox = root / "singlebox/singlebox.sh"
        self.singlebox.parent.mkdir()
        self.singlebox.touch()
        self.runtime = root / "runtime"
        self.profile = self.runtime / "profiles/undercover-player-xiaoman"
        (self.profile / ".bcs").mkdir(parents=True)
        (self.profile / ".bcs/session.json").write_text('{"bot_uuid":"xiaoman"}')
        scope = ("g", {self.profile.name: "xiaoman"}, "local")
        for mock in (patch.object(practice.Path, "cwd", return_value=root),
                     patch.object(practice, "table_scope", return_value=scope)):
            mock.start()
            self.addCleanup(mock.stop)

    def test_play_mode_owns_one_worker_and_restores_after_it_exits(self):
        self.table()
        with (patch.object(practice, "port_open", side_effect=[True, False, True]),
              patch.object(practice, "table_model_settings", return_value={"OPENAI_MODEL": "same-table-model"}),
              patch.object(practice.subprocess, "check_output") as bcs,
              patch.object(practice.subprocess, "run") as run,
              patch.object(practice, "connected_worker") as worker):
            worker.return_value.__enter__.return_value.wait.return_value = 9
            with self.assertRaisesRegex(RuntimeError, "exit 9"):
                practice.practice(None, self.runtime, "bcs-cli", table_model=True)
        bcs.assert_not_called()
        calls = [c for c in run.call_args_list if c.args[0][0] == self.singlebox]
        self.assertEqual([c.args[0][1] for c in calls], ["stop", "start"])
        restart = calls[-1].kwargs["env"]
        self.assertEqual(restart["OPENCLAW_MODEL_CONFIG_SOURCE"], str(self.profile / "openclaw.json"))
        self.assertEqual(restart["SINGLEBOX_MODEL_CONFIG_PREPARED"], "1")
        check = next(c for c in run.call_args_list if "--check-model" in c.args[0])
        self.assertEqual(check.kwargs["env"]["OPENAI_MODEL"], "same-table-model")
        self.assertEqual(worker.call_args.kwargs["env"], check.kwargs["env"])
        self.assertEqual(worker.call_args.args[0][-4:], ["--scope", "g", "--expected-bot", "xiaoman"])

    def test_group_check_failure_does_not_wake_the_referee(self):
        self.table()
        with (patch.object(practice, "open_practice_session") as create,
              patch.object(practice.subprocess, "run") as run):
            for group, session in (("g:room", None), (None, "elsewhere:room"), (None, "g:")):
                with self.assertRaises(ValueError):
                    practice.practice(session, self.runtime, "bcs-cli", group=group)
            run.assert_not_called()
            for failure in ("install", "--check-model"):
                def command(args, **kwargs):
                    if failure in args:
                        raise subprocess.CalledProcessError(1, args)
                run.side_effect = command
                with self.subTest(failure=failure), self.assertRaises(subprocess.CalledProcessError):
                    practice.practice(None, self.runtime, "bcs-cli", group="g")
            create.assert_not_called()

    def test_failed_restoration_keeps_the_completed_receipt_and_exit_error(self):
        self.table()
        result = '{"run":"sm-test","sdk_finals":2,"vote":"我投2号"}'

        def command(args, **kwargs):
            if args[:2] == [self.singlebox, "start"]:
                raise subprocess.CalledProcessError(1, args)

        stderr, stdout = StringIO(), StringIO()
        with (patch.object(practice, "open_practice_session", return_value="g:room"),
              patch.object(practice, "port_open", side_effect=[True, False]),
              patch.object(practice, "connected_worker"),
              patch.object(practice.subprocess, "run", side_effect=command),
              patch.object(practice.subprocess, "check_output", return_value=result.encode("utf-8")),
              redirect_stderr(stderr), redirect_stdout(stdout), self.assertRaises(subprocess.CalledProcessError)):
            practice.practice(None, self.runtime, "bcs-cli", group="g")
        self.assertIn(result, stderr.getvalue().splitlines())
        self.assertEqual(stdout.getvalue(), "")

    def test_group_exercise_requests_a_silent_opening_and_checks_the_returned_group(self):
        call = Mock(return_value={"session_id": "g1:room"})
        self.assertEqual(practice.open_practice_session(call, "g1"), "g1:room")
        self.assertEqual(call.call_args.args[:4], ("session", "create", "--group", "g1"))
        self.assertEqual(call.call_args.args[-2:], ("--group-context-delivery", "inject"))
        for wrong in ("g2:room", "g1:extra:room", "g1:", None):
            call.return_value = {"session_id": wrong}
            with self.assertRaises(ValueError):
                practice.open_practice_session(call, "g1")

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
