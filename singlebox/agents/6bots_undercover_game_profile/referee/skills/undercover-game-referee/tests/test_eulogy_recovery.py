"""One external assignment per verified eulogy dispatch."""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_run_recovery as recovery
from test_undercover_panel import SCRIPT, undercover as uc


class EulogyRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.game = recovery.RunRecoveryTest()
        self.addCleanup(self.game.doCleanups)
        self.game.setUp()
        self.run_info = self.game.settle_ballots([4, 1, 1, 1, 1, 1])
        self.invoke = self.game.invoke

    def resolve(self, answer, *, ok=True):
        console = io.StringIO()
        with contextlib.redirect_stderr(console), patch.object(console, "isatty", return_value=True), \
                patch.object(sys.stdin, "isatty", return_value=True), patch("builtins.input", side_effect=answer):
            return self.invoke("resolve-ping", ok=ok)

    def test_unconfirmed_assignment_cannot_be_repeated_or_resolved_from_chat(self):
        self.invoke("render-ping")
        before = self.game.state()
        status = self.invoke("status", "--full")
        self.assertEqual(status["ping_dispatch"], "unconfirmed")
        self.assertNotIn("dispatch_id", status["pending_ping_detail"])
        self.assertIn("不重复派发", status["next_action"])
        self.assertNotIn("message", self.invoke("render-ping"))
        self.assertEqual(self.invoke("resolve-ping", include_session=False, ok=False)["error"], "NO_SESSION")
        with patch.object(sys.stdin, "isatty", return_value=False):
            self.assertEqual(self.invoke("resolve-ping", ok=False)["error"], "CONSOLE_REQUIRED")
        self.assertEqual(self.invoke("resolve-ping", "--outcome", "not-sent", ok=False)["error"], "BAD_ARGS")
        self.assertEqual(self.resolve(lambda: "unknown", ok=False)["error"], "UNCONFIRMED_PING")
        self.assertEqual(self.game.state(), before)

    def test_failed_reservation_never_exposes_the_assignment(self):
        self.assertEqual(self.invoke("status")["ping_dispatch"], "ready")
        before = self.game.state()
        with patch.object(uc.uc_state, "save_state", side_effect=OSError("write failed")), \
                patch.object(uc, "emit") as emit, self.assertRaises(OSError):
            uc.cmd_render_ping(argparse.Namespace(session=self.game.session))
        emit.assert_not_called()
        self.assertEqual(self.game.state(), before)
        self.assertIn("message", self.invoke("render-ping"))

    def test_worker_reply_still_allows_the_next_round_without_manual_resolution(self):
        ping = self.invoke("render-ping")
        self.assertEqual(self.invoke("status")["ping_dispatch"], "unconfirmed")
        self.assertTrue(self.invoke("mask", "--seat", str(ping["seat"]), "--text", "我最担心四号")["text"])
        self.assertEqual(self.invoke("open-round")["round"], 2)
        self.assertNotIn("ping_dispatch", self.invoke("status"))
        self.assertEqual(self.resolve(lambda: "not-sent", ok=False)["error"], "STALE_PING")

    def test_confirmed_dispatch_cannot_be_released_even_by_a_late_notice(self):
        action = self.game.continuation(self.run_info, "tally", "render-ping")
        self.invoke(*action, include_session=False)
        self.assertEqual(self.resolve(lambda: "sent")["ping_dispatch"], "sent")
        self.assertEqual(self.invoke("status")["ping_dispatch"], "sent")
        self.assertEqual(self.resolve(lambda: "not-sent", ok=False)["error"], "STALE_PING")
        self.assertNotIn("message", self.invoke("render-ping"))
        self.assertNotIn("message", self.invoke(*action, include_session=False))

    def test_interrupted_render_recovers_once_after_verified_non_dispatch(self):
        with patch.object(uc, "emit", side_effect=SystemExit(99)), self.assertRaises(SystemExit):
            uc.cmd_render_ping(argparse.Namespace(session=self.game.session))
        self.assertEqual(self.invoke("status")["ping_dispatch"], "unconfirmed")
        self.assertNotIn("message", self.invoke("render-ping"))
        self.assertEqual(self.resolve(lambda: "not-sent")["ping_dispatch"], "not-sent")
        self.assertEqual(self.invoke("status")["ping_dispatch"], "not-sent")

        def render(_):
            proc = subprocess.run([sys.executable, "-B", str(SCRIPT), "render-ping", "--session", self.game.session],
                                  check=True, capture_output=True, text=True, timeout=10)
            return json.loads(proc.stdout)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(render, range(2)))
        payload, = [r for r in results if "message" in r]
        self.assertEqual((payload["seat"], payload["kind"]), (1, "eulogy"))
        self.assertEqual(sum(r.get("recovery") == "ignored" for r in results), 1)
        status = self.invoke("status", "--full")
        self.assertEqual((status["phase"], status["ping_dispatch"], status["retry_count"]),
                         ("AWAIT_NEXT_ROUND", "unconfirmed", 0))
        self.assertEqual((len(status["eliminated"]), self.game.posts), (1, 2))

    def test_stale_confirmation_cannot_unlock_a_new_dispatch(self):
        self.invoke("render-ping")

        def concurrent_resolution():
            self.resolve(lambda: "not-sent")
            self.assertIn("message", self.invoke("render-ping"))
            return "not-sent"

        self.assertEqual(self.resolve(concurrent_resolution, ok=False)["error"], "STALE_PING")
        self.assertNotIn("message", self.invoke("render-ping"))

    def test_cancelled_or_superseded_ping_cannot_be_released(self):
        self.invoke("render-ping")
        before = self.game.state()
        for changed in ({"terminal_run": "cancelled"}, {"phase": "SPEAK_RUNNING", "pending_ping": None},
                        {"pending_submission": {"scope": {}}}):
            with self.subTest(changed=changed):
                uc.save_state({**before, **changed})
                self.assertEqual(self.resolve(lambda: "not-sent", ok=False)["error"], "STALE_PING")
                self.assertEqual(self.game.state(), {**before, **changed})

    def test_legacy_rendered_marker_is_not_delivery_evidence(self):
        state = self.game.state()
        state.pop("settled_run")
        state["pending_ping"]["rendered"] = True
        uc.save_state(state)
        self.assertEqual(self.invoke("status")["ping_dispatch"], "unconfirmed")
        self.assertNotIn("message", self.invoke("render-ping"))
        self.resolve(lambda: "not-sent")
        self.assertIn("message", self.invoke("render-ping"))
