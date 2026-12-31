"""Recovery is driven by persisted phase and authenticated server facts."""
import argparse
import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_undercover_panel import undercover as uc


class RunRecoveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"BOT_DATA_DIR": temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.base = json.loads((Path(__file__).parent / "fixtures/flow_baseline.json").read_text())[0]["state"]
        self.base["pending_ping"] = None
        self.session = self.base["session_id"]
        self.facts = {}
        self.submissions = []

    def prepare(self, kind, pk=False, phase=None):
        state = copy.deepcopy(self.base)
        state["rounds"][0]["speeches"] = {}
        state["rounds"][0]["votes"] = {}
        state["rounds"][0]["renders"] = {kind: 1}
        if pk:
            state["rounds"][0]["pk"] = copy.deepcopy(state["rounds"][0])
        state["phase"] = phase or (("PK_" if pk else "") + ("SPEAK_RUNNING" if kind == "speak" else "VOTE_RUNNING"))
        key = uc._recovery.scope(state, kind)
        state["recovery"] = {"current": {"state": "submitted", "run_id": "old-run", "kind": kind,
                                           "scope": key, "attempt": 1, "correlation": {}}, "retries": {}}
        uc.save_state(state)
        self.record("old-run", "failed", "node_failed")
        return key

    def record(self, run_id, status, reason, marker=None):
        self.facts[run_id] = {"run_id": run_id, "session_id": self.session,
            "group_id": self.base["group_id"], "created_by": self.base["referee_uuid"], "status": status,
            "client_reference": marker, "terminal_result":
            {"run_id": run_id, "status": status, "schema_version": 1, "reason_category": reason}}

    def cli(self, *args, **kwargs):
        if "query" in args:
            run = args[args.index("--run") + 1]
            return 0, json.dumps(self.facts.get(run, {})), ""
        return 0, '{"allowed":true}', ""

    def submit(self, session, yaml, input_path, *other):
        marker = json.loads(Path(input_path).read_text())["bcs_client_reference"]
        run_id = f"new-run-{len(self.submissions) + 1}"
        self.submissions.append(run_id)
        self.record(run_id, "failed", "node_failed", marker)
        return {"run": {"run_id": run_id}}

    def invoke(self, kind, run_id, retry=True, *, on_slot=None):
        command = uc.cmd_open_round if kind == "speak" else uc.cmd_open_vote
        with patch.object(uc, "bcs_cli", side_effect=self.cli), patch.object(uc, "require_run_slot", side_effect=on_slot), \
             patch.object(uc, "self_lock_hint", return_value=None), patch.object(uc, "submit_run", side_effect=self.submit), \
             patch.object(uc, "emit") as emit:
            command(argparse.Namespace(session=self.session, retry=retry, failed_run=run_id))
        return emit.call_args.args[0]

    def test_two_retries_per_round_and_stage_duplicate_and_third_failure_stop(self):
        for kind in ("speak", "vote"):
            for pk in (False, True):
                with self.subTest(kind=kind, pk=pk):
                    self.submissions.clear(); self.facts.clear()
                    key = self.prepare(kind, pk)
                    first = self.invoke(kind, "old-run")
                    self.assertTrue(first["submitted"])
                    duplicate = self.invoke(kind, "old-run")
                    self.assertEqual(duplicate["action"], "duplicate")
                    second = self.invoke(kind, first["run_id"])
                    self.assertTrue(second["submitted"])
                    with patch.object(uc, "bcs_cli", side_effect=self.cli):
                        self.assertEqual(uc.recovery().inspect(self.session, second["run_id"])["action"], "exhausted")
                    # Human fallback omits --failed-run but must share the same cap.
                    with self.assertRaises(SystemExit), patch.object(uc, "bcs_cli", side_effect=self.cli):
                        (uc.cmd_open_round if kind == "speak" else uc.cmd_open_vote)(
                            argparse.Namespace(session=self.session, retry=True, failed_run=None))
                    state = uc.load_state(self.session)
                    self.assertEqual(state["recovery"]["retries"][key], 2)
                    self.assertEqual(len(self.submissions), 2)

    def test_abort_and_untrusted_cross_session_cannot_restart(self):
        self.prepare("speak")
        self.record("old-run", "aborted", "user_aborted")
        before = uc.state_path(self.session).read_bytes()
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            self.assertEqual(uc.recovery().inspect(self.session, "old-run")["action"], "stopped")
        self.assertEqual(uc.state_path(self.session).read_bytes(), before)
        with self.assertRaises(SystemExit):
            self.invoke("speak", "old-run")
        self.assertEqual(uc.load_state(self.session)["recovery"]["stopped"]["reason"], "user_aborted")
        self.prepare("speak")
        self.facts["old-run"]["session_id"] = "another-session"
        with self.assertRaises(SystemExit), patch.object(uc, "bcs_cli", side_effect=self.cli):
            uc.recovery().inspect(self.session, "old-run")
        self.assertEqual(self.submissions, [])

    def test_late_result_after_round_change_does_not_restart(self):
        self.prepare("speak")
        state = uc.load_state(self.session)
        state["round"] += 1
        uc.save_state(state)
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            self.assertEqual(uc.recovery().inspect(self.session, "old-run")["action"], "stale")

    def test_collected_speeches_open_vote_without_retrying_speech(self):
        self.prepare("speak", phase="AWAIT_VOTE_START")
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            self.assertEqual(uc.recovery().inspect(self.session, "old-run")["action"], "open-vote")
        result = self.invoke("vote", "old-run", retry=False)
        self.assertTrue(result["submitted"])
        self.assertEqual(uc.load_state(self.session)["recovery"].get("retries", {}), {})

    def test_wrong_open_command_does_not_reserve_an_uncertain_submission(self):
        state = copy.deepcopy(self.base)
        state["phase"] = "AWAIT_START"
        uc.save_state(state)
        before = uc.state_path(self.session).read_bytes()
        with patch.object(uc, "emit"), self.assertRaises(SystemExit):
            uc.cmd_open_vote(argparse.Namespace(session=self.session, retry=False, failed_run=None))
        self.assertEqual(uc.state_path(self.session).read_bytes(), before)
        self.assertNotIn("recovery", uc.load_state(self.session))

    def test_ordinary_status_keeps_current_pk_guidance_after_old_vote_failure(self):
        self.prepare("vote")
        state = uc.load_state(self.session)
        state["phase"] = "AWAIT_PK_SPEAK_START"
        uc.save_state(state)

        ordinary, calls = self.status()
        self.assertEqual(calls, 1)
        self.assertIsNone(ordinary["run_result_action"])
        self.assertEqual(ordinary["next_action"], uc.NEXT_ACTION["AWAIT_PK_SPEAK_START"])

        explicit, _ = self.status("old-run")
        self.assertEqual(explicit["run_result_action"]["action"], "stale")

    def test_open_round_after_tie_starts_pk_with_independent_retries(self):
        self.prepare("vote")
        ballot = self.invoke("vote", "old-run")
        votes = {str(seat): f"我投{target}号" for seat, target in enumerate([3, 3, 1, 1, 3, 1], 1)}
        with patch.object(uc, "emit"):
            uc.cmd_votes_set(argparse.Namespace(session=self.session, round=1, stage="regular",
                                               attempt=ballot["attempt"], json=json.dumps(votes)))
        self.assertEqual(uc.load_state(self.session)["phase"], "AWAIT_PK_SPEAK_START")

        speech = self.invoke("speak", None, retry=False)
        self.assertTrue(speech["submitted"])
        self.assertEqual((speech["phase"], speech["round"], speech["attempt"]), ("PK_SPEAK_RUNNING", 1, 1))
        state = uc.load_state(self.session)
        self.assertEqual(uc.current_stage(state)["order"], [1, 3])
        self.assertEqual(state["recovery"]["current"]["scope"], "1:pk:speak")
        self.assertEqual(state["recovery"]["retries"], {"1:regular:vote": 1})

        with self.assertRaises(SystemExit):
            self.invoke("speak", None, retry=False)
        self.assertEqual(uc.load_state(self.session), state)
        self.assertEqual(self.submissions, [ballot["run_id"], speech["run_id"]])

        self.invoke("speak", speech["run_id"])
        self.assertEqual(uc.load_state(self.session)["recovery"]["retries"], {"1:regular:vote": 1, "1:pk:speak": 1})

    def test_stale_collect_and_tally_cannot_overwrite_current_attempt(self):
        for kind, command in (("speak", uc.cmd_speeches_set), ("vote", uc.cmd_votes_set)):
            with self.subTest(kind=kind):
                self.prepare(kind)
                state = uc.load_state(self.session)
                state["recovery"]["current"]["attempt"] = 2
                uc.current_stage(state)["renders"][kind] = 2
                uc.save_state(state)
                args = argparse.Namespace(session=self.session, round=state["round"], stage="regular", attempt=1,
                    json=json.dumps({str(n): "平时偶尔会见到" for n in range(1, 7)}), flag=[])
                with self.assertRaises(SystemExit):
                    command(args)
                after = uc.load_state(self.session)
                self.assertEqual(after["phase"], state["phase"])
                self.assertEqual(uc.current_stage(after)["speeches" if kind == "speak" else "votes"], {})

    def test_rejected_old_votes_leave_current_attempt_accepting_valid_votes(self):
        self.prepare("vote")
        self.assertTrue(self.invoke("vote", "old-run")["submitted"])
        state = uc.load_state(self.session)
        current_attempt = state["recovery"]["current"]["attempt"]
        votes = {str(seat): "我弃权" for seat in uc.current_round(state)["order"]}
        args = argparse.Namespace(session=self.session, round=state["round"],
            stage="regular", attempt=current_attempt - 1, json=json.dumps(votes))
        before = uc.state_path(self.session).read_bytes()
        with self.assertRaises(SystemExit):
            uc.cmd_votes_set(args)
        self.assertEqual(uc.state_path(self.session).read_bytes(), before)
        args.attempt = current_attempt
        with patch.object(uc, "emit"):
            uc.cmd_votes_set(args)
        after = uc.load_state(self.session)
        self.assertEqual(set(uc.current_stage(after)["votes"]), set(votes))
        self.assertTrue(all(vote["note"] == "弃权"
                            for vote in uc.current_stage(after)["votes"].values()))
        self.assertEqual(after["recovery"]["current"]["run_id"],
                         state["recovery"]["current"]["run_id"])

    def test_failed_initial_preparation_leaves_round_unopened(self):
        state = copy.deepcopy(self.base)
        state.update(phase="AWAIT_START", round=0, rounds=[])
        uc.save_state(state)
        with patch.object(uc, "write_run_files", side_effect=OSError("disk full")), \
                self.assertRaises(OSError):
            self.invoke("speak", None, retry=False)
        self.assertEqual(uc.load_state(self.session), state)
        self.assertEqual(self.submissions, [])
        first = self.invoke("speak", None, retry=False)
        self.assertEqual((first["round"], first["attempt"]), (1, 1))
        self.assertEqual(self.submissions, [first["run_id"]])

    def test_local_write_failure_preserves_retry_and_allows_one_resubmission(self):
        for kind in ("speak", "vote"):
            for pk in (False, True):
                with self.subTest(kind=kind, pk=pk):
                    self.submissions.clear()
                    key = self.prepare(kind, pk)
                    before = uc.state_path(self.session).read_bytes()
                    with patch.object(uc, "write_run_files", side_effect=OSError("disk full")), \
                            self.assertRaises(OSError):
                        self.invoke(kind, "old-run")
                    self.assertEqual(self.submissions, [])
                    self.assertEqual(uc.state_path(self.session).read_bytes(), before)
                    self.assertEqual(self.status()[0]["run_result_action"]["action"], "retry-" + kind)

                    retry = self.invoke(kind, "old-run")
                    self.assertEqual(retry["attempt"], 2)
                    self.assertEqual(self.invoke(kind, "old-run")["action"], "duplicate")
                    self.assertEqual(self.submissions, [retry["run_id"]])
                    self.assertEqual(uc.load_state(self.session)["recovery"]["retries"], {key: 1})

    def test_collect_during_slot_wait_preserves_handoff_to_vote(self):
        self.prepare("speak")

        def collect(session, busy):
            state = uc.load_state(session)
            speeches = {str(n): "日常能见到" for n in uc.current_stage(state)["order"]}
            uc.cmd_speeches_set(argparse.Namespace(session=session, round=state["round"],
                stage="regular", attempt=1, json=json.dumps(speeches), flag=[]))

        with self.assertRaises(SystemExit):
            self.invoke("speak", "old-run", on_slot=collect)
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.status()[0]["run_result_action"]["action"], "open-vote")
        self.assertTrue(self.invoke("vote", "old-run", retry=False)["submitted"])
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual(uc.load_state(self.session)["recovery"]["retries"], {})

    def test_compatible_run_receipts(self):
        identity = {"run_id": "one", "session_id": self.session}
        for receipt in (identity, {"run": identity}, {"nodes": [identity]},
                        {"run_id": "one", "run": identity, "nodes": [identity, identity]}):
            with self.subTest(receipt=receipt):
                self.assertEqual(uc._recovery.receipt_run_id(receipt, self.session), "one")

    def test_invalid_run_receipt_keeps_reservation_without_resubmitting(self):
        for receipt in ({"run": None}, {"nodes": [None]}, {"run_id": "   "},
                        {"run_id": "one", "run": {"run_id": "two"}},
                        {"run": {"run_id": "one", "session_id": "another-session"}},
                        {"nodes": [{"run_id": "one"}, {"run_id": "two"}]}):
            with self.subTest(receipt=receipt):
                key = self.prepare("speak")
                calls = []

                def cli(*args, **kwargs):
                    if "run" in args:
                        calls.append(args)
                        return 0, json.dumps(receipt), ""
                    return self.cli(*args, **kwargs)

                args = argparse.Namespace(session=self.session, retry=True, failed_run="old-run")
                with patch.object(uc, "bcs_cli", side_effect=cli), patch.object(uc, "require_run_slot"), \
                     patch("sys.stdout", new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
                    uc.cmd_open_round(args)
                self.assertEqual(json.loads(output.getvalue())["error"], "SUBMISSION_UNCERTAIN")
                self.assertEqual(len(calls), 1)
                saved = uc.load_state(self.session)["recovery"]
                self.assertEqual(saved["current"]["state"], "uncertain")
                self.assertIsNone(saved["current"]["run_id"])
                self.assertEqual(saved["retries"], {key: 1})
                self.assertEqual(saved["processed"]["old-run"], saved["current"]["correlation"]["nonce"])
                with patch("sys.stdout", new_callable=io.StringIO) as replay, self.assertRaises(SystemExit):
                    self.invoke("speak", "old-run")
                self.assertEqual(json.loads(replay.getvalue())["error"], "SUBMISSION_UNCERTAIN")
                self.assertFalse(self.submissions)
                self.assertEqual(uc.load_state(self.session)["recovery"], saved)

    def test_conflicting_vote_receipt_can_reconcile_by_nonce(self):
        key = self.prepare("vote", pk=True)
        with patch.object(uc, "bcs_cli", side_effect=self.cli), patch.object(uc, "require_run_slot"), \
             patch.object(uc, "submit_run", return_value={"run_id": "wrong", "run": {"run_id": "accepted"}}), \
             patch("sys.stdout", new_callable=io.StringIO) as output, self.assertRaises(SystemExit):
            uc.cmd_open_vote(argparse.Namespace(session=self.session, retry=True, failed_run="old-run"))
        self.assertEqual(json.loads(output.getvalue())["error"], "SUBMISSION_UNCERTAIN")
        self.assertNotIn("wrong", output.getvalue())
        saved = uc.load_state(self.session)["recovery"]
        self.record("accepted", "failed", "node_failed", saved["current"]["correlation"]["nonce"])
        self.assertTrue(self.invoke("vote", "accepted")["submitted"])
        self.assertEqual(self.invoke("vote", "accepted")["action"], "duplicate")
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual(uc.load_state(self.session)["recovery"]["retries"], {key: 2})

    def test_lost_response_is_reconciled_by_nonce_without_blind_resubmission(self):
        self.prepare("speak")
        def lost(session, yaml, input_path, *other):
            marker = json.loads(Path(input_path).read_text())["bcs_client_reference"]
            saved = uc.load_state(session)["recovery"]
            self.assertEqual(saved["current"]["state"], "uncertain")
            self.assertEqual(saved["current"]["attempt"], 2)
            self.assertEqual(saved["current"]["correlation"]["nonce"], marker)
            self.assertEqual(saved["processed"]["old-run"], marker)
            self.assertEqual(saved["retries"], {"1:regular:speak": 1})
            self.record("accepted-but-lost", "failed", "node_failed", marker)
            raise RuntimeError("response lost")
        with patch.object(uc, "bcs_cli", side_effect=self.cli), patch.object(uc, "require_run_slot"), \
             patch.object(uc, "submit_run", side_effect=lost), self.assertRaises(RuntimeError):
            uc.cmd_open_round(argparse.Namespace(session=self.session, retry=True, failed_run="old-run"))
        self.assertEqual(uc.load_state(self.session)["recovery"]["current"]["state"], "uncertain")
        with patch.object(uc, "bcs_cli", side_effect=self.cli):
            result = uc.recovery().inspect(self.session, "accepted-but-lost")
        self.assertEqual(result["action"], "retry-speak")
        self.assertEqual(uc.load_state(self.session)["recovery"]["current"]["state"], "uncertain")
        self.assertTrue(self.invoke("speak", "accepted-but-lost")["submitted"])

    def test_lost_response_with_unrelated_nonce_cannot_be_reconciled(self):
        self.prepare("speak")
        def lost(session, yaml, input_path, *other):
            self.record("unrelated-run", "failed", "node_failed", "different-reference")
            raise RuntimeError("response lost")
        with patch.object(uc, "bcs_cli", side_effect=self.cli), patch.object(uc, "require_run_slot"), \
             patch.object(uc, "submit_run", side_effect=lost), self.assertRaises(RuntimeError):
            uc.cmd_open_round(argparse.Namespace(session=self.session, retry=True, failed_run="old-run"))
        with patch.object(uc, "bcs_cli", side_effect=self.cli), self.assertRaises(SystemExit):
            uc.recovery().inspect(self.session, "unrelated-run")
        self.assertEqual(uc.load_state(self.session)["recovery"]["current"]["state"], "uncertain")
        self.assertEqual(self.submissions, [])

    def status(self, failed_run=None):
        with patch.object(uc, "bcs_cli", side_effect=self.cli) as cli, patch.object(uc, "emit") as emit:
            uc.cmd_status(argparse.Namespace(session=self.session, full=False, failed_run=failed_run))
        return emit.call_args.args[0], cli.call_count

    def test_ordinary_status_detects_failure_and_returns_executable_recovery_without_writing(self):
        import shlex
        for kind in ("speak", "vote"):
            for pk in (False, True):
                with self.subTest(kind=kind, pk=pk):
                    self.prepare(kind, pk)
                    before = uc.state_path(self.session).read_bytes()
                    ordinary, calls = self.status()
                    explicit, explicit_calls = self.status("old-run")
                    self.assertEqual(calls, 1)
                    self.assertEqual(explicit_calls, 1)
                    self.assertEqual(ordinary, explicit)
                    self.assertEqual(ordinary["run_result_action"]["action"], "retry-" + kind)
                    self.assertIn(ordinary["command"], ordinary["next_action"])
                    argv = shlex.split(ordinary["command"])
                    self.assertEqual(argv[1], "open-round" if kind == "speak" else "open-vote")
                    self.assertEqual(argv[argv.index("--failed-run") + 1], "old-run")
                    self.assertIn("--retry", argv)
                    self.assertEqual(uc.state_path(self.session).read_bytes(), before)
                    self.assertEqual(self.submissions, [])
                    for secret in self.base["words"].values():
                        self.assertNotIn(secret, json.dumps(ordinary, ensure_ascii=False))

    def test_status_running_and_completed_preserve_normal_handoff(self):
        for status in ("running", "completed"):
            self.prepare("speak")
            self.record("old-run", status, None)
            result, calls = self.status()
            self.assertEqual(calls, 1)
            self.assertNotIn("command", result)
            self.assertEqual(result["next_action"], uc.NEXT_ACTION["SPEAK_RUNNING"])
            self.assertEqual(self.submissions, [])

    def test_status_stops_for_abort_exhaustion_and_uncertainty_without_writing(self):
        for case in ("abort", "exhausted", "uncertain"):
            key = self.prepare("speak")
            state = uc.load_state(self.session)
            if case == "abort":
                self.record("old-run", "aborted", "user_aborted")
            elif case == "exhausted":
                state["recovery"]["retries"][key] = 2
            else:
                state["recovery"]["current"].update(state="uncertain", run_id=None)
            uc.save_state(state)
            before = uc.state_path(self.session).read_bytes()
            result, calls = self.status()
            self.assertEqual(result["run_result_action"]["action"], "stopped" if case == "abort" else case)
            self.assertEqual(calls, 0 if case == "uncertain" else 1)
            self.assertNotIn("command", result)
            self.assertNotEqual(result["next_action"], uc.NEXT_ACTION["SPEAK_RUNNING"])
            self.assertEqual(uc.state_path(self.session).read_bytes(), before)

    def test_query_failure_does_not_emit_local_wait_or_write_state(self):
        self.prepare("speak")
        before = uc.state_path(self.session).read_bytes()
        with patch.object(uc, "bcs_cli", return_value=(1, "private raw error", "")), \
             patch.object(uc, "emit") as emit, self.assertRaises(SystemExit):
            uc.cmd_status(argparse.Namespace(session=self.session, full=False))
        emit.assert_not_called()
        self.assertEqual(uc.state_path(self.session).read_bytes(), before)

    def test_status_without_submission_or_finished_does_not_query(self):
        for phase in ("AWAIT_START", "FINISHED"):
            state = copy.deepcopy(self.base)
            state["phase"] = phase
            uc.save_state(state)
            result, calls = self.status()
            self.assertEqual(calls, 0)
            self.assertNotIn("command", result)

    def test_open_rechecks_server_after_status_and_never_reopens_an_active_run(self):
        self.prepare("speak")
        self.assertEqual(self.status()[0]["run_result_action"]["action"], "retry-speak")
        self.record("old-run", "running", None)
        with self.assertRaises(SystemExit):
            self.invoke("speak", "old-run")
        self.assertEqual(self.submissions, [])

    def test_open_rechecks_round_after_status(self):
        self.prepare("speak")
        self.status()
        state = uc.load_state(self.session)
        state["round"] += 1
        uc.save_state(state)
        self.assertEqual(self.invoke("speak", "old-run")["action"], "stale")
        self.assertEqual(self.submissions, [])

    def test_concurrent_duplicate_recovery_submits_only_once(self):
        from concurrent.futures import ThreadPoolExecutor
        self.prepare("speak")
        args = argparse.Namespace(session=self.session, retry=True, failed_run="old-run")
        with patch.object(uc, "bcs_cli", side_effect=self.cli), patch.object(uc, "require_run_slot"), \
             patch.object(uc, "submit_run", side_effect=self.submit), patch.object(uc, "emit"), \
             ThreadPoolExecutor(max_workers=2) as workers:
            results = [workers.submit(uc.cmd_open_round, args) for _ in range(2)]
            for result in results:
                result.result(timeout=10)
        self.assertEqual(len(self.submissions), 1)
        saved = uc.load_state(self.session)["recovery"]
        self.assertEqual(list(saved["retries"].values()), [1])
        self.assertEqual(list(saved["processed"]), ["old-run"])


class NonFinalCancellationAndPkBoundaryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"BOT_DATA_DIR": temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.base = json.loads((Path(__file__).parent / "fixtures/flow_baseline.json").read_text())[0]["state"]
        self.base["pending_ping"] = None
        self.session = self.base["session_id"]
        self.facts = {}
        self.submissions = []
        self.queries = 0
        self.fail_query = False

    def nonce(self, ch="a"):
        return ch * 32

    def record(self, run_id, status, reason=None, marker=None):
        terminal = ({"run_id": run_id, "status": status, "schema_version": 1, "reason_category": reason}
                    if status in ("failed", "aborted") else None)
        self.facts[run_id] = {
            "run_id": run_id, "session_id": self.session,
            "group_id": self.base["group_id"], "created_by": self.base["referee_uuid"],
            "status": status, "client_reference": self.nonce() if marker is None else marker,
            "terminal_result": terminal,
        }

    def setup_state(self, phase, *, kind="vote", pk_stage=False, run_id="prev-run",
                    state_name="submitted", stopped=None, pending_ping=None, nonce=None):
        state = copy.deepcopy(self.base)
        state["phase"] = phase
        state["pending_ping"] = pending_ping
        rnd = state["rounds"][0]
        rnd["renders"] = {"speak": 1, "vote": 1}
        if pk_stage:
            rnd["pk"] = {
                "order": [1, 3],
                "speeches": {} if phase == "PK_SPEAK_RUNNING" else {"1": {"display": "甲"}, "3": {"display": "乙"}},
                "votes": {} if phase in ("PK_SPEAK_RUNNING", "AWAIT_PK_VOTE_START", "PK_VOTE_RUNNING") else {"1": {"display": "我投3号", "target": 3}},
                "counts": {} if phase in ("PK_SPEAK_RUNNING", "AWAIT_PK_VOTE_START", "PK_VOTE_RUNNING") else {"3": 1},
                "tie": False, "eliminated": None if phase != "AWAIT_NEXT_ROUND" else 3,
                "tallied": phase == "AWAIT_NEXT_ROUND", "renders": {"speak": 1, "vote": 1},
            }
        if phase == "SPEAK_RUNNING":
            rnd["speeches"] = {}
        if phase == "VOTE_RUNNING":
            rnd["votes"] = {}
        scope_key = f"{state['round']}:{'pk' if pk_stage and (phase.startswith(('PK_', 'AWAIT_PK_')) or (phase == 'AWAIT_NEXT_ROUND' and kind == 'vote')) else 'regular'}:{kind}"
        current = {"state": state_name, "run_id": run_id if state_name == "submitted" else None,
                   "kind": kind, "scope": scope_key, "attempt": 1,
                   "correlation": {"nonce": self.nonce() if nonce is None else nonce}}
        state["recovery"] = {"current": current, "retries": {}}
        if stopped is not None:
            state["recovery"]["stopped"] = stopped
        uc.save_state(state)
        return state

    def cli(self, *args, **kwargs):
        if "query" in args:
            self.queries += 1
            if self.fail_query:
                return 1, "", "private cli diagnostic"
            run = args[args.index("--run") + 1]
            if run not in self.facts:
                return 1, "", "403 Forbidden"
            return 0, json.dumps(self.facts[run]), ""
        return 0, '{"allowed":true}', ""

    def submit(self, session, yaml, input_path, *other):
        marker = json.loads(Path(input_path).read_text())["bcs_client_reference"]
        run_id = f"next-run-{len(self.submissions) + 1}"
        self.submissions.append(run_id)
        self.record(run_id, "completed", None, marker)
        return {"run": {"run_id": run_id}}

    def call_json(self, command, *, on_slot=None, **kwargs):
        import contextlib
        import io
        out = io.StringIO()
        with patch.object(uc, "bcs_cli", side_effect=self.cli), \
             patch.object(uc, "require_run_slot", side_effect=on_slot), \
             patch.object(uc, "self_lock_hint", return_value=None), \
             patch.object(uc, "submit_run", side_effect=self.submit), \
             contextlib.redirect_stdout(out):
            try:
                command(argparse.Namespace(session=self.session, **kwargs))
            except SystemExit as exc:
                self.assertEqual(exc.code, 2)
        return json.loads(out.getvalue())

    def test_cancelled_previous_run_blocks_ordinary_handoff_and_persists_stop(self):
        ping = {"kind": "eulogy", "seat": 1, "bot_name": "玩家稳健老陈", "player": "稳健老陈"}
        cases = [
            ("AWAIT_VOTE_START", "speak", False, uc.cmd_open_vote, {"retry": False, "failed_run": None}, None),
            ("AWAIT_PK_VOTE_START", "speak", True, uc.cmd_open_vote, {"retry": False, "failed_run": None}, None),
            ("AWAIT_PK_SPEAK_START", "vote", False, uc.cmd_open_round, {"retry": False, "failed_run": None}, None),
            ("AWAIT_NEXT_ROUND", "vote", False, uc.cmd_open_round, {"retry": False, "failed_run": None}, None),
            ("AWAIT_NEXT_ROUND", "vote", True, uc.cmd_open_round, {"retry": False, "failed_run": None}, None),
            ("AWAIT_NEXT_ROUND", "vote", False, uc.cmd_render_ping, {}, ping),
            ("AWAIT_NEXT_ROUND", "vote", True, uc.cmd_render_ping, {}, ping),
        ]
        terminations = [
            ("aborted", "user_aborted", "user_aborted"),
            ("aborted", None, "scope_invalid"),
            ("failed", None, "scope_invalid"),
        ]
        for phase, prev_kind, pk_stage, command, kwargs, pending_ping in cases:
            for status_name, reason, expected_reason in terminations:
                with self.subTest(phase=phase, pk=pk_stage, command=command.__name__,
                                  status=status_name, reason=reason):
                    self.submissions.clear(); self.facts.clear(); self.queries = 0
                    self.setup_state(phase, kind=prev_kind, pk_stage=pk_stage, pending_ping=pending_ping)
                    self.record("prev-run", status_name, reason)
                    res = self.call_json(command, **kwargs)
                    self.assertEqual(res.get("error"), "RECOVERY_STOPPED")
                    self.assertEqual(self.submissions, [])
                    for secret in self.base["words"].values():
                        self.assertNotIn(secret, json.dumps(res, ensure_ascii=False))
                    saved = uc.load_state(self.session)["recovery"]
                    self.assertEqual(saved["stopped"], {"run_id": "prev-run", "reason": expected_reason})
                    # Subsequent status short-circuits with 0 queries and hides pending_ping.
                    self.queries = 0
                    status = self.call_json(uc.cmd_status, full=False, failed_run=None)
                    self.assertEqual(self.queries, 0)
                    self.assertEqual(status["run_result_action"]["action"], "stopped")
                    self.assertIsNone(status["pending_ping"])
                    self.assertNotIn("command", status)

    def test_cancellation_during_slot_wait_blocks_ordinary_handoff(self):
        # Running -> aborted during require_run_slot: post-slot recheck catches abort.
        self.setup_state("AWAIT_VOTE_START", kind="speak")
        self.record("prev-run", "running")

        def cancel_while_waiting(session, busy):
            self.record("prev-run", "aborted", "user_aborted")

        res = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None, on_slot=cancel_while_waiting)
        self.assertEqual(res.get("error"), "RECOVERY_STOPPED")
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.queries, 2)
        self.assertEqual(uc.load_state(self.session)["recovery"]["stopped"]["reason"], "user_aborted")

        # Running -> completed during require_run_slot: succeeds after post-slot recheck.
        self.submissions.clear(); self.facts.clear(); self.queries = 0
        self.setup_state("AWAIT_VOTE_START", kind="speak")
        self.record("prev-run", "running")

        def complete_while_waiting(session, busy):
            self.record("prev-run", "completed")

        res = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None, on_slot=complete_while_waiting)
        self.assertTrue(res.get("submitted"))
        self.assertEqual(len(self.submissions), 1)
        self.assertEqual(self.queries, 2)

        # Already completed before slot wait: only 1 query needed.
        self.submissions.clear(); self.facts.clear(); self.queries = 0
        self.setup_state("AWAIT_VOTE_START", kind="speak")
        self.record("prev-run", "completed")
        res = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None)
        self.assertTrue(res.get("submitted"))
        self.assertEqual(self.queries, 1)

        # Persisted stop written concurrently during slot wait short-circuits post-slot recheck.
        self.submissions.clear(); self.facts.clear(); self.queries = 0
        self.setup_state("AWAIT_VOTE_START", kind="speak")
        self.record("prev-run", "running")

        def persist_stop_while_waiting(session, busy):
            state = uc.load_state(session)
            state["recovery"]["stopped"] = {"run_id": "prev-run", "reason": "user_aborted"}
            uc.save_state(state)

        res = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None, on_slot=persist_stop_while_waiting)
        self.assertEqual(res.get("error"), "RECOVERY_STOPPED")
        self.assertEqual(self.submissions, [])
        self.assertEqual(self.queries, 1)

    def test_handoff_allows_non_cancel_failure_and_keeps_transient_query_error_retryable(self):
        ping = {"kind": "eulogy", "seat": 1, "bot_name": "玩家稳健老陈", "player": "稳健老陈"}
        self.setup_state("AWAIT_NEXT_ROUND", kind="vote", pending_ping=ping)
        self.record("prev-run", "failed", "publication_failed")
        ping_res = self.call_json(uc.cmd_render_ping)
        self.assertTrue(ping_res.get("ok"))
        self.assertEqual(ping_res["kind"], "eulogy")
        self.assertNotIn("stopped", uc.load_state(self.session)["recovery"])

        # Transient query failure stops without persisting stopped; retrying succeeds.
        self.setup_state("AWAIT_VOTE_START", kind="speak")
        self.record("prev-run", "completed")
        self.fail_query = True
        failed = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None)
        self.assertEqual(failed.get("error"), "RUN_FACTS_UNAVAILABLE")
        self.assertNotIn("private cli diagnostic", json.dumps(failed))
        self.assertNotIn("stopped", uc.load_state(self.session)["recovery"])
        self.fail_query = False
        ok = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None)
        self.assertTrue(ok.get("submitted"))

        # Mismatched nonce, inconsistent terminal_result, unknown status, or damaged recovery blocks handoff.
        for case, expected_error in (("bad_nonce", "SUBMISSION_UNCERTAIN"),
                                     ("extra_terminal", "RUN_RESULT_UNAVAILABLE"),
                                     ("unknown_status", "RUN_RESULT_UNAVAILABLE"),
                                     ("empty_recovery", "SUBMISSION_UNCERTAIN")):
            with self.subTest(case=case):
                self.submissions.clear()
                self.setup_state("AWAIT_VOTE_START", kind="speak")
                self.record("prev-run", "completed")
                if case == "bad_nonce":
                    self.facts["prev-run"]["client_reference"] = "b" * 32
                elif case == "extra_terminal":
                    self.facts["prev-run"]["terminal_result"] = {"status": "aborted"}
                elif case == "unknown_status":
                    self.facts["prev-run"]["status"] = "unexpected"
                else:
                    state = uc.load_state(self.session)
                    state["recovery"] = {}
                    uc.save_state(state)
                res = self.call_json(uc.cmd_open_vote, retry=False, failed_run=None)
                self.assertEqual(res.get("error"), expected_error)
                self.assertEqual(self.submissions, [])
                self.assertNotIn("stopped", uc.load_state(self.session)["recovery"])

    def test_persisted_stop_blocks_late_collect_and_tally_writes_across_regular_and_pk(self):
        stopped = {"run_id": "prev-run", "reason": "user_aborted"}
        cases = [
            ("SPEAK_RUNNING", "speak", False, uc.cmd_speeches_set,
             {"round": 1, "stage": "regular", "attempt": 1, "flag": [],
              "json": json.dumps({str(i): "平时偶尔会见到" for i in range(1, 7)})}),
            ("PK_SPEAK_RUNNING", "speak", True, uc.cmd_speeches_set,
             {"round": 1, "stage": "pk", "attempt": 1, "flag": [],
              "json": json.dumps({"1": "补充说明一下", "3": "再换个角度说"})}),
            ("VOTE_RUNNING", "vote", False, uc.cmd_votes_set,
             {"round": 1, "stage": "regular", "attempt": 1,
              "json": json.dumps({str(i): "我投3号" if i != 3 else "我投1号" for i in range(1, 7)})}),
            ("PK_VOTE_RUNNING", "vote", True, uc.cmd_votes_set,
             {"round": 1, "stage": "pk", "attempt": 1,
              "json": json.dumps({str(i): "我投3号" if i != 3 else "我投1号" for i in range(1, 7)})}),
            # Wrong phase on a stopped game must still report RECOVERY_STOPPED rather than stale NEXT_ACTION.
            ("AWAIT_VOTE_START", "speak", False, uc.cmd_speeches_set,
             {"round": 1, "stage": "regular", "attempt": 1, "flag": [],
              "json": json.dumps({str(i): "迟到发言" for i in range(1, 7)})}),
        ]
        for phase, kind, pk_stage, command, kwargs in cases:
            with self.subTest(phase=phase, command=command.__name__):
                self.setup_state(phase, kind=kind, pk_stage=pk_stage, stopped=stopped)
                before = uc.state_path(self.session).read_bytes()
                res = self.call_json(command, **kwargs)
                self.assertEqual(res.get("error"), "RECOVERY_STOPPED")
                self.assertEqual(uc.state_path(self.session).read_bytes(), before)
        # Direct require_submission guard also refuses stopped games.
        stopped_state = self.setup_state("VOTE_RUNNING", kind="vote", stopped=stopped)
        direct = self.call_json(lambda args: uc.require_submission(stopped_state, args, "vote"),
                                round=1, stage="regular", attempt=1)
        self.assertEqual(direct.get("error"), "RECOVERY_STOPPED")

    def test_persisted_stop_short_circuits_nonfinal_status_and_open_without_bcs_query(self):
        stopped = {"run_id": "prev-run", "reason": "scope_invalid"}
        ping = {"kind": "eulogy", "seat": 1, "bot_name": "玩家稳健老陈", "player": "稳健老陈"}
        for phase in ("SPEAK_RUNNING", "AWAIT_VOTE_START", "AWAIT_NEXT_ROUND"):
            with self.subTest(phase=phase):
                self.queries = 0; self.facts.clear(); self.submissions.clear()
                state = self.setup_state(phase, kind="speak" if "VOTE" not in phase else "vote",
                                         stopped=stopped, pending_ping=ping if phase == "AWAIT_NEXT_ROUND" else None)
                state["recovery"]["processed"] = {"older-run": self.nonce("b")}
                uc.save_state(state)
                # self.facts is empty -> any BCS query would fail with 403.
                ordinary = self.call_json(uc.cmd_status, full=False, failed_run=None)
                explicit = self.call_json(uc.cmd_status, full=False, failed_run="older-run")
                for st in (ordinary, explicit):
                    self.assertEqual(st["run_result_action"]["action"], "stopped")
                    self.assertEqual(st["run_result_action"]["failed_run_id"], "prev-run")
                    self.assertIsNone(st["pending_ping"])
                    self.assertNotIn("command", st)
                self.assertEqual(self.call_json(uc.cmd_open_round, retry=True, failed_run="older-run").get("error"), "RECOVERY_STOPPED")
                self.assertEqual(self.call_json(uc.cmd_open_vote, retry=False, failed_run=None).get("error"), "RECOVERY_STOPPED")
                if phase == "AWAIT_NEXT_ROUND":
                    self.assertEqual(self.call_json(uc.cmd_render_ping).get("error"), "RECOVERY_STOPPED")
                self.assertEqual(self.queries, 0)
                self.assertEqual(self.submissions, [])

    def test_low_level_render_cannot_bypass_stopped_or_uncertain_while_offline_stays_intact(self):
        for scenario, expected in (("stopped", "RECOVERY_STOPPED"), ("uncertain", "SUBMISSION_UNCERTAIN")):
            for phase, command, retry in (("AWAIT_NEXT_ROUND", uc.cmd_render_speak_run, False),
                                          ("SPEAK_RUNNING", uc.cmd_render_speak_run, True),
                                          ("AWAIT_VOTE_START", uc.cmd_render_vote_run, False),
                                          ("VOTE_RUNNING", uc.cmd_render_vote_run, True)):
                with self.subTest(scenario=scenario, phase=phase, command=command.__name__):
                    self.setup_state(
                        phase,
                        kind="speak" if "SPEAK" in phase else "vote",
                        state_name="uncertain" if scenario == "uncertain" else "submitted",
                        stopped={"run_id": "prev-run", "reason": "user_aborted"} if scenario == "stopped" else None,
                    )
                    before = uc.state_path(self.session).read_bytes()
                    res = self.call_json(command, retry=retry)
                    self.assertEqual(res.get("error"), expected)
                    self.assertEqual(uc.state_path(self.session).read_bytes(), before)

        # Offline game without recovery tracking preserves local render-* and render-ping.
        offline = copy.deepcopy(self.base)
        offline["phase"] = "AWAIT_NEXT_ROUND"
        offline["pending_ping"] = {"kind": "eulogy", "seat": 1, "bot_name": "玩家稳健老陈", "player": "稳健老陈"}
        uc.save_state(offline)
        self.queries = 0
        self.assertTrue(self.call_json(uc.cmd_render_ping).get("ok"))
        self.assertTrue(self.call_json(uc.cmd_render_speak_run, retry=False).get("ok"))
        self.assertEqual(self.queries, 0)

    def test_pk_vote_failure_after_tally_to_await_next_round_preserves_handoff(self):
        ping = {"kind": "eulogy", "seat": 3, "bot_name": "玩家话痨小满", "player": "话痨小满"}
        for pending_ping in (ping, None):
            for reason in ("publication_failed", "node_failed"):
                with self.subTest(has_ping=bool(pending_ping), reason=reason):
                    self.submissions.clear(); self.facts.clear(); self.queries = 0
                    self.setup_state("AWAIT_NEXT_ROUND", kind="vote", pk_stage=True,
                                     run_id="pk-vote-run", pending_ping=pending_ping)
                    self.record("pk-vote-run", "failed", reason)
                    self.record("regular-vote-run", "failed", "node_failed")
                    explicit = self.call_json(uc.cmd_status, full=False, failed_run="pk-vote-run")
                    ordinary = self.call_json(uc.cmd_status, full=False, failed_run=None)
                    for st in (explicit, ordinary):
                        self.assertEqual(st["run_result_action"]["action"], "follow-status")
                        self.assertEqual(st["next_action"], uc.NEXT_ACTION["AWAIT_NEXT_ROUND"])
                        self.assertNotIn("command", st)
                        self.assertEqual(st["pending_ping"], "玩家话痨小满" if pending_ping else None)
                    # An older regular vote from the same round remains stale.
                    stale = self.call_json(uc.cmd_status, full=False, failed_run="regular-vote-run")
                    self.assertEqual(stale["run_result_action"]["action"], "stale")
                    # Following AWAIT_NEXT_ROUND handoff advances cleanly to round 2.
                    if pending_ping:
                        self.assertTrue(self.call_json(uc.cmd_render_ping).get("ok"))
                    opened = self.call_json(uc.cmd_open_round, retry=False, failed_run=None)
                    self.assertTrue(opened.get("submitted"))
                    self.assertEqual((opened["round"], opened["phase"]), (2, "SPEAK_RUNNING"))

    def test_read_only_status_then_late_collect_or_tally_still_blocks_next_external_action(self):
        # status --failed-run is read-only and speeches-set/votes-set stay local, so a late
        # node write before stopped is persisted can advance local phase while recovery.current
        # still binds the cancelled run. Any subsequent status or external handoff still stops.
        speeches = json.dumps({str(i): "平时偶尔会见到" for i in range(1, 7)})
        pk_speeches = json.dumps({"1": "补充描述一下", "3": "换个角度说明"})
        tie_votes = json.dumps({str(s): f"我投{t}号" for s, t in enumerate([3, 3, 1, 1, 3, 1], 1)})
        elim_votes = json.dumps({str(s): "我投1号" if s != 1 else "我投3号" for s in range(1, 7)})
        cases = [
            ("SPEAK_RUNNING", "speak", False, uc.cmd_speeches_set,
             {"round": 1, "stage": "regular", "attempt": 1, "flag": [], "json": speeches},
             "AWAIT_VOTE_START", uc.cmd_open_vote, {"retry": False, "failed_run": None}),
            ("PK_SPEAK_RUNNING", "speak", True, uc.cmd_speeches_set,
             {"round": 1, "stage": "pk", "attempt": 1, "flag": [], "json": pk_speeches},
             "AWAIT_PK_VOTE_START", uc.cmd_open_vote, {"retry": False, "failed_run": None}),
            ("VOTE_RUNNING", "vote", False, uc.cmd_votes_set,
             {"round": 1, "stage": "regular", "attempt": 1, "json": tie_votes},
             "AWAIT_PK_SPEAK_START", uc.cmd_open_round, {"retry": False, "failed_run": None}),
            ("VOTE_RUNNING", "vote", False, uc.cmd_votes_set,
             {"round": 1, "stage": "regular", "attempt": 1, "json": elim_votes},
             "AWAIT_NEXT_ROUND", uc.cmd_render_ping, {}),
            ("PK_VOTE_RUNNING", "vote", True, uc.cmd_votes_set,
             {"round": 1, "stage": "pk", "attempt": 1, "json": elim_votes},
             "AWAIT_NEXT_ROUND", uc.cmd_open_round, {"retry": False, "failed_run": None}),
        ]
        for phase, kind, pk_stage, late_cmd, late_kwargs, next_phase, handoff_cmd, handoff_kwargs in cases:
            with self.subTest(phase=phase, next_phase=next_phase, handoff=handoff_cmd.__name__):
                self.submissions.clear(); self.facts.clear(); self.queries = 0
                self.setup_state(phase, kind=kind, pk_stage=pk_stage, run_id="cancelled-run")
                self.record("cancelled-run", "aborted", "user_aborted")
                before = uc.state_path(self.session).read_bytes()
                # 1. Read-only status --failed-run observes cancellation without persisting stopped.
                inspected = self.call_json(uc.cmd_status, full=False, failed_run="cancelled-run")
                self.assertEqual(inspected["run_result_action"]["action"], "stopped")
                self.assertEqual(uc.state_path(self.session).read_bytes(), before)
                # 2. A late local collect/tally write before stop persistence advances local phase,
                #    leaving recovery.current bound to the cancelled run.
                late = self.call_json(late_cmd, **late_kwargs)
                self.assertTrue(late.get("ok"))
                self.assertEqual(late["phase"], next_phase)
                # 3. Ordinary status still queries BCS, reports stopped, and hides pending_ping.
                after_late = self.call_json(uc.cmd_status, full=False, failed_run=None)
                self.assertEqual(after_late["run_result_action"]["action"], "stopped")
                self.assertIsNone(after_late["pending_ping"])
                self.assertNotIn("command", after_late)
                # 4. Next external transition persists stopped and blocks without submitting/pinging.
                blocked = self.call_json(handoff_cmd, **handoff_kwargs)
                self.assertEqual(blocked.get("error"), "RECOVERY_STOPPED")
                self.assertEqual(self.submissions, [])
                self.assertEqual(uc.load_state(self.session)["recovery"]["stopped"],
                                 {"run_id": "cancelled-run", "reason": "user_aborted"})
                # 5. Once persisted, further status and late writes short-circuit with 0 BCS queries.
                self.queries = 0
                self.assertEqual(self.call_json(uc.cmd_status, full=False, failed_run=None)["run_result_action"]["action"], "stopped")
                self.assertEqual(self.call_json(late_cmd, **late_kwargs).get("error"), "RECOVERY_STOPPED")
                self.assertEqual(self.queries, 0)

    def test_pk_speak_collected_then_failed_opens_pk_vote_while_abort_stops(self):
        self.setup_state("AWAIT_PK_VOTE_START", kind="speak", pk_stage=True, run_id="pk-speak-run")
        self.record("pk-speak-run", "failed", "publication_failed")
        st = self.call_json(uc.cmd_status, full=False, failed_run="pk-speak-run")
        self.assertEqual(st["run_result_action"]["action"], "open-vote")
        opened = self.call_json(uc.cmd_open_vote, retry=False, failed_run="pk-speak-run")
        self.assertTrue(opened.get("submitted"))
        self.assertEqual(opened["phase"], "PK_VOTE_RUNNING")
        self.assertEqual(uc.load_state(self.session)["recovery"]["retries"], {})


if __name__ == "__main__":
    unittest.main()
