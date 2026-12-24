"""The first-use record must distinguish automated and assisted trials from a first self-report."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from evidence import check_exclusive as guard
import first_use
import practice_join


def sample():
    return {"run": "sm-e740bf35-3fd8-4ec9-8fdb-74c323fad13e", "sdk_finals": 2, "speech_chars": 16,
            "speech_violations": 0, "vote": "我投1号",
            "timing": {"session_created_at_ms": 1000, "run_created_at_ms": 1300,
                       "run_completed_at_ms": 1600, "elapsed_seconds": 0.6, "within_30_minutes": True}}


class FirstUseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.runtime = self.root / "runtime"
        self.single = self.root / "singlebox/singlebox.sh"
        self.single.parent.mkdir()
        self.single.touch()
        self.output = StringIO()
        self.log = StringIO()
        self.actions = []
        bots = json.loads((practice_join.HERE.parent / "bots.json").read_text(encoding="utf-8"))["bots"]
        participants = []
        for item in bots:
            name = item["profile"]
            file = self.runtime / "profiles" / name / ".bcs/session.json"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps(dict(bot_uuid=name, bcs_url="ws://localhost", token="fixture")), encoding="utf-8")
            participants.append({"actor_kind": "bot", "bot_uuid": name,
                                 "role": "manager" if item["source"] == "referee" else "worker"})
        participants.insert(0, {"actor_kind": "human", "bot_uuid": "user", "role": "worker"})
        self.group = {"group_id": "private-group", "group_strategy": "manager_worker", "coordinator_bot": "undercover-referee", "participants": participants}
        self.groups = [self.group]
        self.ready = self.active = True

    def invoke(self, responses, *, tty=True, reread=None, restart=True, port=True, restored=True,
               fail_at=None, pages=None):
        data = StringIO(responses)
        data.isatty = lambda: tty

        def command(args, **kwargs):
            if fail_at and fail_at in args:
                raise subprocess.CalledProcessError(1, args)
            if args[0] == self.single:
                self.actions.append(args[1])
                if args[1] == "start" and not restart:
                    raise subprocess.CalledProcessError(1, args)

        def check(args, **kwargs):
            self.assertIn("private-group:practice", args)
            if "--run" in args:
                self.actions.append("reread")
                self.assertEqual(args[-1], sample()["run"])
                return json.dumps(reread or sample()).encode()
            self.actions.append("submit")
            return json.dumps(sample()).encode()

        with (patch.object(first_use.sys, "stdin", data), redirect_stdout(self.output), redirect_stderr(self.log),
              patch.object(practice_join.Path, "cwd", return_value=self.root),
              patch.object(guard, "bcs_get", return_value=self.page(), side_effect=pages),
              patch.object(practice_join, "table_model_settings", return_value={}),
              patch.object(practice_join, "open_practice_session", return_value="private-group:practice") as create,
              patch.object(practice_join, "port_open", side_effect=[port] * 6 + [True, False, True] + [restored] * 6),
              patch.object(first_use, "roster_active", side_effect=lambda *_: self.active if "start" in self.actions else self.ready) as online,
              patch.object(practice_join, "connected_worker"),
              patch.object(practice_join.subprocess, "run", side_effect=command),
              patch.object(practice_join.subprocess, "check_output", side_effect=check)):
            self.create_session, self.online = create, online
            first_use.guided(practice_join.practice, self.runtime, "bcs-cli")
            self.assertEqual(create.call_args.args[1], "private-group")

    def saved(self):
        files = list(self.runtime.rglob("first-use-*.json"))
        self.assertEqual(len(files), 1)
        raw = files[0].read_text(encoding="utf-8")
        self.assertNotIn("private", raw)
        self.assertNotIn(str(self.root), raw)
        return json.loads(raw)

    def page(self):
        return dict(actor_id="undercover-player-xiaoman", offset=0, total=len(self.groups), items=self.groups)

    def test_all_handoffs_refuse_shared_identity_before_side_effects(self):
        other = dict(self.group, group_id="other", coordinator_bot="other-referee")
        self.groups.append(other)
        with (patch.object(practice_join.Path, "cwd", return_value=self.root),
              patch.object(guard, "bcs_get", return_value=self.page()) as get,
              patch.object(practice_join, "table_model_settings") as model,
              patch.object(practice_join, "subprocess") as commands):
            for session, group in ((None, None), (None, "private-group"), ("private-group:room", None)):
                with self.subTest(session=session, group=group), self.assertRaisesRegex(ValueError, "独占"):
                    practice_join.practice(session, self.runtime, "cli", group=group, table_model=True)
            self.assertEqual(get.call_count, 3)
            model.assert_not_called()
            self.assertFalse(commands.mock_calls)
        with self.assertRaisesRegex(ValueError, "独占"):
            self.invoke("private-group\n", tty=False)
        self.assertFalse(self.actions)

    def test_untrusted_group_page(self):
        page = self.page()
        seats = self.group["participants"]
        for change in (dict(total=2), dict(total=True), dict(offset=1), dict(actor_id="other"),
                       dict(items=[]), dict(items=[dict(self.group, participants=seats[:-1])]),
                       dict(items=[dict(self.group, group_strategy="broadcast")]),
                       dict(items=[dict(self.group, driver_bot="other")]),
                       dict(items=[dict(self.group, participants=seats + seats[1:2])])):
            with (self.subTest(change=change), patch.object(guard, "bcs_get", return_value={**page, **change}),
                  self.assertRaisesRegex(ValueError, "独占")):
                guard.membership("ws://localhost", page["actor_id"], "fixture")

    def test_change_during_handoff_always_restores_without_submitting(self):
        page = self.page()
        switched = dict(page, items=[dict(self.group, group_id="replacement")])
        for calls, actions in ((1, []), (2, []), (3, []), (4, ["stop", "start"]), (5, ["stop", "start"]),
                               (6, ["stop", "submit", "start"])):
            self.actions.clear()
            with self.subTest(calls=calls), self.assertRaisesRegex(ValueError, "独占"):
                self.invoke("private-group\n", tty=False, pages=[page] * calls + [switched, page])
            self.assertEqual(self.actions, actions)
            self.assertEqual(self.create_session.called, calls >= 3)

    def test_confirm_unique_six_bot_group(self):
        self.invoke("1\n\n1\n1\n")
        self.assertNotIn("请等到命令退出", self.log.getvalue())
        feedback, = (s for s in self.log.getvalue().splitlines() if s.startswith("可复制反馈"))
        self.assertIn("原六席已恢复，复查一致", feedback)
        self.assertIn("30 分钟内", feedback)
        for private in (str(self.root), "private", sample()["run"]):
            self.assertNotIn(private, feedback)
        self.assertIn("private-group", self.log.getvalue())
        self.assertTrue(self.saved()["six_ports_restored"])
        self.assertTrue(self.saved()["six_active_restored"])
        self.assertEqual(set(self.online.call_args.args[1]), {b["bot_uuid"] for b in self.group["participants"][1:]})

    def test_inactive_roster_stops_before_install_or_model_use(self):
        self.ready = False
        with self.assertRaisesRegex(RuntimeError, "BCS"):
            self.invoke("private-group\n", tty=False, fail_at="venv")
        self.create_session.assert_not_called()
        self.assertEqual(self.actions, [])
        self.assertEqual(self.saved()["incomplete_at"], "select_group")

    def test_open_ports_do_not_prove_registration(self):
        self.active = False
        with (patch.object(first_use.time, "monotonic", side_effect=[0, 31]),
              self.assertRaisesRegex(RuntimeError, "BCS")):
            self.invoke("private-group\n", tty=False)
        record = self.saved()
        self.assertEqual(record["incomplete_at"], "restore")
        self.assertNotIn("six_active_restored", record)
        self.assertNotIn("reread", self.actions)

    def test_bcs_status_requires_the_original_uuid_and_dynamic_status(self):
        path = self.root / "session.json"
        path.write_text(json.dumps({"bcs_url": "ws://127.0.0.1:21000/demo/ws/bot", "token": "private"}))
        with patch.object(guard, "HTTPConnection") as client:
            conn = client.return_value
            response = conn.getresponse.return_value
            for code, identity, status, expected in ((200, "bot:a", "active", True), (200, "other", "active", False),
                                                     (200, "bot:a", "idle", False), (302, "bot:a", "active", False)):
                response.status = code
                response.read.return_value = json.dumps(dict(bot_uuid=identity, status="active",
                                                             dynamic_status=dict(status=status))).encode()
                self.assertIs(first_use.roster_active(path, ["bot:a"]), expected)
                self.assertEqual(conn.request.call_args.args[:2], ("GET", "/demo/bots/bot%3Aa"))
            self.assertEqual(conn.request.call_count, 4)
            self.assertEqual(conn.close.call_count, 4)
        path.write_text(json.dumps({"bcs_url": "ws://external.invalid/ws/bot", "token": "private"}))
        self.assertFalse(first_use.roster_active(path, ["bot:a"]))

    def test_group_with_driver_bot_key(self):
        self.group["driver_bot"] = self.group.pop("coordinator_bot")
        self.invoke("private-group\n", tty=False)
        self.assertTrue(self.saved()["complete"])

    def test_download_failure_leaves_no_practice_session_or_interrupted_seat(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("private-group\n", tty=False, fail_at="install")
        self.create_session.assert_not_called()
        self.assertEqual(self.actions, [])
        self.assertEqual(self.saved()["incomplete_at"], "install")

    def test_preflight_failure_leaves_no_practice_session_or_interrupted_seat(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("private-group\n", tty=False, fail_at="--check-model")
        self.create_session.assert_not_called()
        self.assertEqual(self.actions, [])
        self.assertEqual(self.saved()["incomplete_at"], "preflight")

    def test_wrong_group_stops_before_session_creation_or_handoff(self):
        with self.assertRaises(ValueError):
            self.invoke("2\nwrong\n")
        self.assertEqual(self.actions, [])
        self.assertEqual(self.saved()["incomplete_at"], "select_group")

    def test_piped_run_is_automated_and_rechecks_existing_run_after_restoring(self):
        self.invoke("private-group:old\n", tty=False)
        record = self.saved()
        self.assertEqual(self.actions, ["stop", "submit", "start", "reread"])
        self.assertEqual(json.loads(self.output.getvalue()), record)
        self.assertEqual(record["operator"], "automation")
        self.assertEqual(record["help"], "automated")
        self.assertIn("自动化", first_use.review(record))
        self.assertIn("有效票", self.log.getvalue())
        with self.assertRaises(ValueError):
            first_use.review(dict(record, operator="first_self_report"))
        with self.assertRaises(ValueError):
            first_use.review(dict(record, elapsed_ms=dict(record["elapsed_ms"], verified=-1)))
        with self.assertRaises(ValueError):
            first_use.review(dict(record, within_30_minutes=False))
        self.assertTrue(record["complete"] and record["within_30_minutes"])
        self.assertEqual(list(record["elapsed_ms"]), ["input_ready", "first_receipt", "restored", "verified"])

    def test_manual_retry_after_failed_first_attempt_cannot_be_counted_as_first(self):
        with self.assertRaises(RuntimeError):
            self.invoke("1\nprivate-group\n", port=False)
        self.invoke("1\nprivate-group\n1\n")
        result = json.loads(self.output.getvalue())
        self.assertEqual(result["operator"], "repeat")
        self.assertEqual(result["local_attempt"], 2)
        log = self.runtime / "undercover-openai-agents"
        counts = first_use.summary(log)
        self.assertEqual((counts["attempts"], counts["unfinished"], counts["unassisted_first"]), (2, 1, 0))
        (log / "first-use-copy.json").write_text(json.dumps(result), encoding="utf-8")
        with self.assertRaises(ValueError):
            first_use.summary(log)

    def test_cannot_open_another_first_attempt_while_waiting_for_feedback(self):
        original = first_use.ask

        def answer(prompt, choices=None):
            if "指导" in prompt:
                with self.assertRaisesRegex(RuntimeError, "Another practice"):
                    first_use.guided(lambda *a, **kw: self.fail("Second attempt ran"), self.runtime, "bcs-cli")
            return original(prompt, choices)

        with patch.object(first_use, "ask", side_effect=answer):
            self.invoke("1\nprivate-group\n1\n")
        self.assertEqual(self.saved()["local_attempt"], 1)

    def test_suspended_clock_keeps_both_local_intervals_and_never_shortens_the_limit(self):
        receipt = sample()
        receipt["timing"].update(run_completed_at_ms=4000, elapsed_seconds=3.0)
        ticks = [0, 1, 1_000, 2_000, 3_000]
        wall = [0, 1, 3_000, 4_000, 1_800_001]
        with (patch(f"{__name__}.sample", return_value=receipt),
              patch.object(first_use.time, "monotonic_ns", side_effect=[t * 1_000_000 for t in ticks]),
              patch.object(first_use.time, "time_ns", side_effect=[t * 1_000_000 for t in wall])):
            self.invoke("1\nprivate-group\n1\n")
        record = self.saved()
        self.assertEqual(record["elapsed_ms"]["verified"], 3000)
        self.assertEqual(record["wall_elapsed_ms"]["verified"], 1_800_001)
        self.assertFalse(record["within_30_minutes"])
        self.assertIn("超时", first_use.review(record))
        record["wall_elapsed_ms"]["first_receipt"] = 500
        with self.assertRaisesRegex(ValueError, "BCS timing"):
            first_use.review(record)

    def test_live_and_offline_clocks_must_agree_before_success(self):
        slow = sample()
        slow["timing"].update(run_completed_at_ms=13000, elapsed_seconds=12)
        with patch(f"{__name__}.sample", return_value=slow), self.assertRaisesRegex(ValueError, "BCS timing"):
            self.invoke("private-group\n", tty=False)
        self.assertEqual(self.output.getvalue(), "")
        self.assertEqual(first_use.review(self.saved()), "未完成")

    def test_abstention_is_reported_but_not_counted_as_a_successful_first_ballot(self):
        with patch(f"{__name__}.sample", return_value=dict(sample(), vote="我弃权")):
            self.invoke("1\nprivate-group\n1\n")
        counts = first_use.summary(self.runtime / "undercover-openai-agents")
        self.assertEqual((counts["abstentions"], counts["unassisted_first"]), (1, 0))
        self.assertIn("弃权，未取得有效票", self.log.getvalue())

    def test_legacy_receipt_without_bcs_restoration_is_readable_but_not_a_pass(self):
        self.invoke("1\nprivate-group\n1\n")
        record = self.saved()
        for key in ("format", "six_active_restored", "wall_elapsed_ms"):
            del record[key]
        path, = self.runtime.rglob("first-use-*.json")
        path.write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(first_use.summary(path.parent)["unassisted_first"], 0)

    def test_impossible_clock_or_missing_post_restore_check_cannot_pass(self):
        self.invoke("1\nprivate-group\n1\n")
        report = self.saved()
        with self.assertRaises(ValueError):
            first_use.review(dict(report, six_ports_restored=False))
        with self.assertRaises(ValueError):
            first_use.review(dict(report, six_active_restored=False))
        for missing in ("six_active_restored", "wall_elapsed_ms", "elapsed_ms"):
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                first_use.review({k: v for k, v in report.items() if k != missing})
        with self.assertRaises(ValueError):
            first_use.review(dict(report, local_attempt=2))
        report["elapsed_ms"] = dict.fromkeys(report["elapsed_ms"], 0)
        report["receipt"]["timing"].update(run_completed_at_ms=4000, elapsed_seconds=3.0)
        with self.assertRaises(ValueError):
            first_use.review(report)
        with self.assertRaises(ValueError):
            first_use.review({"complete": False})

    def test_partial_restoration_stops_before_reread(self):
        with self.assertRaises(RuntimeError):
            self.invoke("private-group\n", tty=False, restored=False)
        self.assertEqual(self.saved()["incomplete_at"], "restore")
        self.assertNotIn("reread", self.actions)

    def test_first_reader_with_help_and_slow_setup_is_not_an_independent_pass(self):
        times = [0, 10**9, 1799 * 10**9, 1800 * 10**9, 1800 * 10**9 + 1]
        with patch.object(first_use.time, "monotonic_ns", side_effect=times):
            self.invoke("1\nprivate-group\n2\n")
        record = self.saved()
        self.assertEqual((record["operator"], record["help"]), ("first_self_report", "assisted"))
        self.assertTrue(record["receipt"]["timing"]["within_30_minutes"])
        self.assertFalse(record["within_30_minutes"])
        self.assertIn("有指导", first_use.review(record))
        self.assertIn("超时", first_use.review(record))

    def test_incomplete_feedback_cannot_be_reported_as_independent(self):
        with self.assertRaisesRegex(ValueError, "Input ended"):
            self.invoke("2\nprivate-group\n")
        record = self.saved()
        self.assertEqual(record["operator"], "repeat")
        self.assertFalse(record["complete"])
        self.assertEqual(record["incomplete_at"], "feedback")
        self.assertEqual(first_use.review(record), "未完成")
        self.assertNotIn("within_30_minutes", record)
        self.assertEqual(self.output.getvalue(), "")

    def test_original_seat_failure_preserves_receipt_but_no_success_or_reread(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke("private-group\n", tty=False, restart=False)
        record = self.saved()
        self.assertEqual(record["receipt"], sample())
        self.assertEqual(record["incomplete_at"], "restore")
        self.assertEqual(self.actions, ["stop", "submit", "start"])
        self.assertEqual(self.output.getvalue(), "")

    def test_reread_must_match(self):
        with self.assertRaisesRegex(ValueError, "reread"):
            self.invoke("private-group\n", tty=False, reread=dict(sample(), vote="我弃权"))
        self.assertEqual(self.saved()["incomplete_at"], "reread")
        self.assertEqual(self.output.getvalue(), "")

    def test_invalid_input_stays_local_and_each_attempt_is_preserved(self):
        for value in ("https://example.invalid", ":empty", "private-group:old:more"):
            with self.assertRaises(ValueError):
                self.invoke(value + "\n", tty=False)
        paths = list(self.runtime.rglob("first-use-*.json"))
        self.assertEqual(len(paths), 3)
        for path in paths:
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["incomplete_at"], "instructions")
        self.assertEqual(self.actions, [])

    def test_first_reader_with_no_help_at_the_exact_deadline(self):
        with patch.object(first_use.time, "monotonic_ns", side_effect=[0, 1, 2, 3, 1800 * 10**9]):
            self.invoke("1\nprivate-group\n1\n")
        record = self.saved()
        self.assertEqual((record["operator"], record["help"]), ("first_self_report", "none"))
        self.assertTrue(record["within_30_minutes"])
        self.assertIn("首次操作（自报），无指导", first_use.review(record))

    def test_missing_initial_port_does_not_swap_seats(self):
        with self.assertRaises(RuntimeError):
            self.invoke("private-group\n", tty=False, port=False)
        self.assertFalse(self.saved()["complete"])
        self.assertEqual(self.actions, [])

    def test_exports_only_the_expected_game_fields(self):
        self.assertEqual(first_use.safe_receipt(dict(sample(), secret="private")), sample())
        for key, value in (("run", "private"), ("vote", "private"), ("speech_chars", 26),
                           ("speech_violations", False), ("timing", dict(sample()["timing"], elapsed_seconds=1))):
            with self.subTest(key=key), self.assertRaises(ValueError):
                first_use.safe_receipt(dict(sample(), **{key: value}))
