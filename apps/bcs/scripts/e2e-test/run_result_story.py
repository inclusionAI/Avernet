#!/usr/bin/env python3
"""Exercise StateMachine terminal events and creator Sends on an isolated BCS."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import URLError

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "docs/specs/2026-12-21-state-machine-manager-wakeup"))
from reproduce import BCS, STORIES, begin, register_players, stop
from fixed_loop_story import bot_node, segment
from private_result_context import PrivateResultContext
from result_queue_story import ResultQueueStory
from run_result_expiry import RunResultExpiry


class IsolatedBcs(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, BOT_DATA_DIR=str(self.work)))
        self.story = ResultQueueStory(SimpleNamespace(human="001", mock_sink_url=None))
        self.binary = Path(os.getenv("BCS_BINARY", BCS / "target/debug/bcs")).resolve()
        self.env = dict(SERVER_ENV="local", RUST_LOG="info", NO_COLOR="1", BCS_AUTH_MOCK="1",
                        BCS_DATA_DIR=str(self.work), AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE=secrets.token_hex(32),
                        BCS_SECRET_BCN_GROUP_SESSION_WS_JWT=secrets.token_hex(32))
        if profile := os.environ.get("LLVM_PROFILE_FILE"):
            self.env["LLVM_PROFILE_FILE"] = profile
        config = (BCS / "configs/bcs-config-local.toml").read_text()
        self.assertIn('bind = "127.0.0.1"', config)
        self.assertIn('path = "bcs.db"', config)
        config = config.replace("port = 21000", "port = 0").replace('mock_user_id = "000000"', 'mock_user_id = "001"')
        config = config.replace("allow_loopback = false", "allow_loopback = true")
        config = config.replace("[bcsfuse]\nenabled = true", "[bcsfuse]\nenabled = false")
        self.config = self.work / "bcs-config-local.toml"
        self.config.write_text(config)
        self.start_server()
        self.db = self.enterContext(closing(sqlite3.connect((self.work / "bcs.db").as_uri() + "?mode=ro", uri=True)))

    def start_server(self):
        log = self.work / "server.log"
        with log.open("w") as output:
            self.server = subprocess.Popen([self.binary, "-c", self.config], cwd=self.work,
                                           env=self.env, stdout=output, stderr=output)
        self.addCleanup(stop, self.server)

        def healthy():
            self.assertIsNone(self.server.poll(), "BCS exited during startup")
            for line in log.read_text(errors="replace").splitlines():
                if "BCS_LISTENING " in line:
                    address = json.loads(line.partition("BCS_LISTENING ")[2])["address"]
                    self.assertTrue(address.startswith("127.0.0.1:"))
                    self.story.args.base_url = f"http://{address}"
                    try:
                        self.story.request("/health")
                        return True
                    except URLError:
                        return False
            return False

        self.story.wait("isolated BCS", healthy, bool)


class RunResultStory(PrivateResultContext, RunResultExpiry, IsolatedBcs):
    def setUp(self):
        super().setUp()
        # Keep the HTTP receiver, DB and signing keys alive across BCS restarts.
        ready = self.work / "ready"
        mock = subprocess.Popen([sys.executable, "-B", STORIES / "http_provider_judge_mock.py", "--ready-file", ready],
                                cwd=self.work, stdout=subprocess.DEVNULL)
        self.addCleanup(stop, mock)
        self.story.args.mock_url = self.story.wait("local provider",
            lambda: ready.read_text().strip() if ready.exists() else "", bool)
        self.story.setup()
        register_players(self.story)
        self.manager = self.story.args.driver

    def begin(self, bot_only=False):
        self.sid, self.run_id, self.opening = begin(self.story, self.db, timeout_ms=5000, bot_only=bot_only)
        self.path = f"/state-machine-runs/{self.run_id}"
        self.key = f"run-result:{self.run_id}"
        self.first = self.next_send(self.story.observer)

    def sends(self, bot):
        return [r for r in self.story.captured() if r["body"].get("method") == "chat.send"
                and r["body"].get("session_id") == self.sid
                and r["body"]["to_bot"]["provider_bot_ref"] == bot["provider_bot_ref"]]

    def next_send(self, bot, index=0):
        return self.story.wait("chat.send to expected Bot", lambda: self.sends(bot),
                               lambda rows: len(rows) > index)[index]

    def events(self):
        return self.db.execute(
            "SELECT event_type, data_json, actor_json FROM bcs_events WHERE session_id=? AND run_id=? "
            "AND event_type IN ('state_machine.run.failed', 'state_machine.run.aborted', 'state_machine.run.completed')",
            (self.sid, self.run_id)).fetchall()

    def checkpoints(self):
        return self.db.execute(
            "SELECT operation_key, status, payload_json FROM bcs_collaboration_delivery_checkpoints "
            "WHERE aggregate_id=? AND operation_kind='run_result'", (self.run_id,)).fetchall()

    def deliveries(self):
        return self.db.execute(
            "SELECT source_message_id, kind, status FROM bcs_message_deliveries "
            "WHERE session_id=? AND target_bot_id=? AND delivery_id<>?",
            (self.sid, self.manager, self.opening)).fetchall()

    def check_terminal(self, status):
        self.story.wait("terminal Run", lambda: self.story.request(self.path)["run"]["status"],
                        lambda value: value == status)
        self.assertEqual(self.db.execute(
            "SELECT session_kind, status FROM bcs_group_sessions WHERE session_id=?",
            (self.sid,)).fetchall(), [("chat", "running")])
        self.assertEqual(self.db.execute(
            "SELECT run_id FROM bcs_state_machine_runs WHERE session_id=?", (self.sid,)).fetchall(), [(self.run_id,)])
        # The terminal status, public event and private intent must already be committed together.
        self.assertEqual(([row[0] for row in self.events()], [row[0] for row in self.checkpoints()]),
                         ([f"state_machine.run.{status}"], [] if status == "completed" else [self.key]),
                         f"manager deliveries={len(self.deliveries())}, Sends={len(self.sends(self.story.driver))}")

    def check_private_result(self, status, reason, node=None, attempt=None, completed=(),
                             *, workflow="谁是卧底 第1轮 发言"):
        self.check_terminal(status)
        [(_, data, actor)] = self.events()
        self.assertEqual(json.loads(actor)["type"], "system")
        public = json.loads(data)
        self.assertTrue(public.pop("completed_at"))
        expected = {"status": status, "reason": reason}
        if node is not None:
            expected.update(node_id=node, attempt=attempt)
        self.assertEqual(public, expected)
        request = self.next_send(self.story.driver)
        self.assertEqual(request["body"]["from"]["actor_id"], "bcs_state_machine")
        [(_, _, payload)] = self.checkpoints()
        text = json.loads(payload)["content"]
        header, raw = text.splitlines()
        self.assertEqual(header, "[State Machine Run Result]")
        self.assertEqual(json.loads(raw), {
            "run_id": self.run_id, "workflow": workflow, "status": status,
            "node_id": node, "attempt": attempt, "reason": reason, "completed_nodes": list(completed),
        })
        self.assertTrue(any(text in block.get("text", "") for block in request["body"]["message"]["content"]))
        if self.deliveries() != [(self.key, "send", "completed")]:
            self.complete_send(request)
        self.story.wait("checkpoint handoff", self.checkpoints, lambda rows: rows[0][1] == "delivered")
        self.assertEqual(len(self.sends(self.story.driver)), 1)
        recipients = [r["body"]["to_bot"]["provider_bot_ref"] for r in self.story.captured()
                      if r["body"].get("session_id") == self.sid and header in json.dumps(r["body"])]
        self.assertEqual(recipients, [self.story.driver["provider_bot_ref"]])
        [message] = self.db.execute(
            "SELECT message_id, client_msg_id, sender_id, sender_type, visibility_domain, audience_kind, "
            "audience_actor_ids_json, content FROM bcs_messages "
            "WHERE session_id=? AND run_id=? AND message_type='run_result'", (self.sid, self.run_id)).fetchall()
        self.assertEqual(message[:6], (self.key, self.key, "bcs_state_machine", "system", "state_machine", "directed"))
        self.assertEqual(json.loads(message[6]), [self.manager])
        self.assertEqual(json.loads(message[7]), {"text": text})
        [(kind, target, delivery_id)] = self.db.execute(
            "SELECT kind, target_bot_id, delivery_id FROM bcs_message_deliveries WHERE source_message_id=?",
            (self.key,)).fetchall()
        self.assertEqual((kind, target), ("send", self.manager))
        self.assertEqual(self.progress()["path"], "managed")
        self.assertEqual(self.progress()["delivery_id"], delivery_id)
        history = self.story.request(f"/sessions/{self.sid}/messages")
        lookup = self.story.request(
            f"/openapi/v1/collaboration/messages/{segment(self.key)}/deliveries?session_id={segment(self.sid)}",
            status=403)
        public_read = json.dumps([history, lookup], ensure_ascii=False)
        self.assertNotIn(header, public_read)
        # Legitimate public speeches may be in history. None can be copied to the result.
        notification = json.dumps([request["body"], public, lookup], ensure_ascii=False)
        for marker in ("隐词甲", "隐词乙", "private-provider-error", "private-cancellation"):
            self.assertNotIn(marker, public_read)
            self.assertNotIn(marker, notification)
        for marker in ("private-human-input", "private-artifact"):
            self.assertNotIn(marker, notification)
        self.assertFalse(self.db.execute(
            "SELECT event_id FROM bcs_events WHERE event_type='message.created' AND subject_id=?",
            (self.key,)).fetchall())

    def progress(self):
        return json.loads(self.db.execute(
            "SELECT progress_json FROM bcs_collaboration_delivery_checkpoints WHERE operation_key=?",
            (self.key,)).fetchone()[0])

    def complete_send(self, request):
        self.story.callback(request, self.story.driver, "received")
        self.story.wait("private Send completion", self.deliveries, lambda rows: rows == [(self.key, "send", "completed")])

    def cancel(self, reason, **kwargs):
        self.story.post(self.path + "/cancel", {"reason": reason},
                        headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]}, **kwargs)

    def test_completed(self):
        self.begin()
        self.story.callback(self.first, self.story.observer, "fixture-first")
        self.story.wait("human input", lambda: self.story.request(self.path + "/pending-human-nodes"), bool)
        self.story.post(self.path + "/nodes/speak_2/respond", {"content": "fixture-human"})
        for bot in self.story.bots[2:]:
            self.story.callback(self.next_send(bot), bot, "fixture-player")
        self.story.callback(self.next_send(self.story.driver), self.story.driver, "fixture-collect")
        self.check_terminal("completed")
        result = self.next_send(self.story.driver, index=1)
        self.assertIn("fixture-collect", json.dumps(result["body"]["message"]))
        self.story.callback(result, self.story.driver, "received")
        key = f"state-machine-result:{self.run_id}"
        self.story.wait("success Send completion", self.deliveries, lambda rows: rows == [(key, "send", "completed")])
        self.assertEqual(len(self.sends(self.story.driver)), 2)

    def test_human_timeout(self):
        self.begin()
        self.story.callback(self.first, self.story.observer, "private-artifact")
        pending = self.story.wait("human input", lambda: self.story.request(self.path + "/pending-human-nodes"), bool)
        self.assertEqual([p["node_id"] for p in pending], ["speak_2"])
        # The Human cannot cancel a Bot-created Run containing HumanInput.
        self.story.post(self.path + "/cancel", {"reason": "forbidden"}, status=403)
        self.assertEqual(self.story.request(self.path)["run"]["status"], "running")
        self.assertFalse(self.events() or self.checkpoints() or self.deliveries() or self.sends(self.story.driver))
        self.check_private_result("failed", "human_timeout", "speak_2", 0, ["speak_1"])
        self.story.post(self.path + "/nodes/speak_2/respond", {"content": "late"}, status=409)
        self.check_terminal("failed")

    def test_creator_cancel(self):
        self.begin(bot_only=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.cancel, ("private-cancellation", "duplicate")))
        self.story.callback(self.first, self.story.observer, "stale-player-output")
        self.check_private_result("aborted", "user_aborted")
        self.assertNotIn("stale-player-output", json.dumps(self.story.request(f"/sessions/{self.sid}/messages")))

    def test_player_error(self):
        self.begin()
        self.assertIn("隐词甲", json.dumps(self.first["body"], ensure_ascii=False))
        self.story.callback(self.first, self.story.observer, "private-artifact")
        self.story.wait("human input", lambda: self.story.request(self.path + "/pending-human-nodes"), bool)
        self.story.post(self.path + "/nodes/speak_2/respond", {"content": "private-human-input"})
        bot = self.story.bots[2]
        third = self.next_send(bot)
        self.fail_task(third, bot)
        self.check_private_result("failed", "node_failed", "speak_3", 0, ["speak_1", "speak_2"])

    def fail_task(self, request, bot, *, status=200):
        response = self.story.wait("player failure", lambda: self.story.post("/bot/events", {
            "run_id": request["body"]["id"], "state": "error", "message": {"text": "private-provider-error"},
        }, headers={"X-BCN-Provider-Id": self.story.provider["provider_id"],
                    "Authorization": "Bearer " + bot["bot_runtime_token"]}, status=(status, 409)),
            lambda body: body.get("error") != "transport_conflict")
        if status == 500:
            self.assertEqual(response["error"], "internal_error")
        else:
            self.assertTrue(response["ok"])

    def test_creator_notified_only_after_worker_retries_exhausted(self):
        worker = self.story.observer
        group = self.story.post("/groups", {
            "driver_bot": self.manager, "label": "Review",
            "participants": [{"bot_uuid": bot} for bot in (self.manager, worker["bot_uuid"], "human_001")],
        })
        self.sid = self.story.post(f"/groups/{group['id']}/sessions", {"session_title": "Review"})["session_id"]
        # Both the default session and the new session occupy the creator's
        # single delivery slot until their opening messages are acknowledged.
        for index in range(2):
            opening = self.story.wait("session opening", lambda: [
                row for row in self.story.captured() if row["body"].get("method") == "chat.send"
                and row["body"]["to_bot"]["provider_bot_ref"] == self.story.driver["provider_bot_ref"]
            ], lambda rows: len(rows) > index)[index]
            self.story.callback(opening, self.story.driver, "ready")
        [(self.opening,)] = self.db.execute(
            "SELECT delivery_id FROM bcs_message_deliveries WHERE session_id=? AND target_bot_id=?",
            (self.sid, self.manager)).fetchall()
        self.story.post("/control/provider/clear", mock=True)
        definition = {
            "name": "Review", "participants": {"worker": {"required": True}},
            "runtime": {"kind": "state_machine", "state_machine": {
                "defaults": {"max_attempts": 2},
                "nodes": {"review": {**bot_node("Review"), "final_output": True}},
            }},
        }
        run = self.story.post(f"/sessions/{self.sid}/state-machine-runs", {
            "definition_yaml": json.dumps(definition), "input": {"question": "Review this release"},
            "participant_bindings": {"worker": {"source": "manual", "bot_ids": [worker["bot_uuid"]]}},
        }, headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]})
        self.run_id = run["run"]["run_id"]
        self.path = f"/state-machine-runs/{self.run_id}"
        self.key = f"run-result:{self.run_id}"
        first = self.next_send(worker)
        self.fail_task(first, worker)
        retry = self.next_send(worker, index=1)
        self.assertNotEqual(first["body"]["id"], retry["body"]["id"])
        self.assertEqual(self.story.request(self.path)["run"]["status"], "running")
        self.assertFalse(self.events() or self.checkpoints() or self.sends(self.story.driver))
        self.fail_task(retry, worker)
        self.check_private_result("failed", "node_failed", "review", 1, workflow="Review")
        self.assertEqual(len(self.sends(worker)), 2)

    def test_close_session_before_dispatch(self):
        self.begin(bot_only=True)
        policy = self.story.test_policy
        policy["pause_dispatch"] = True
        self.story.replace_policy(policy)
        self.cancel("private-cancellation")
        self.story.wait("queued result", self.deliveries, lambda rows: rows == [(self.key, "send", "queued")])
        self.story.post(f"/sessions/{self.sid}/complete", {"output": {"summary": "closed"}},
                        headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]})
        policy["pause_dispatch"] = False
        self.story.replace_policy(policy)
        self.story.wait("closed session rejects dispatch", self.deliveries,
                        lambda rows: len(rows) == 1 and rows[0][2] in ("cancelled", "failed"))
        self.assertFalse(self.sends(self.story.driver))
        self.assertFalse(any(self.key in json.dumps(r["body"]) for r in self.story.captured()))

    def test_restart_unknown_private_send_requires_audited_stop(self):
        self.begin(bot_only=True)
        self.assertIsNone(self.story.test_policy.get("queue_ttl_ms"))
        self.assertEqual(self.story.test_policy["bots"][self.manager]["max_running"], 1)
        self.cancel("private-cancellation")
        self.next_send(self.story.driver)  # Provider received it, but never sends a callback.
        self.story.wait("managed handoff", self.checkpoints, lambda rows: rows[0][1] == "delivered")
        self.assertEqual(self.deliveries(), [(self.key, "send", "dispatching")])
        self.server.kill()
        self.server.wait(timeout=5)
        self.start_server()
        self.story.wait("unknown after restart", self.deliveries,
                        lambda rows: rows == [(self.key, "send", "unknown")])
        [(other,)] = self.db.execute(
            "SELECT session_id FROM bcs_group_sessions WHERE group_id=? AND session_id<>?",
            (self.story.groups[-1], self.sid)).fetchall()
        for sid in (self.sid, other):
            self.story.post(f"/sessions/{sid}/chat", {"message": f"continue-{sid}"})
        self.story.wait("both sessions blocked", lambda: self.db.execute(
            "SELECT session_id FROM bcs_message_deliveries WHERE target_bot_id=? AND kind='send' "
            "AND status='queued' AND (session_id=? OR wait_reason='bot_capacity')",
            (self.manager, self.sid)).fetchall(), lambda rows: sorted(rows) == sorted([(self.sid,), (other,)]))

        path = f"/openapi/v1/collaboration/messages/{segment(self.key)}/deliveries"
        lookup = path + f"?session_id={segment(self.sid)}"
        [row] = self.story.request(lookup)
        self.assertEqual((row["status"], row["target_bot_id"]), ("unknown", self.manager))
        self.assertEqual(row["delivery_id"], self.progress()["delivery_id"])
        query = f"/openapi/v1/collaboration/sessions/{segment(self.sid)}/message-deliveries/query"
        self.assertEqual(self.story.post(query, {"message_ids": [self.key]}), [row])
        self.story.post(query, {"message_ids": [self.key, "unrelated"]}, status=403)
        self.assertEqual(self.story.post(query, {"client_msg_id": self.key}), [])
        self.story.post(path + "/cancel", {"session_id": self.sid}, status=403)
        resolve = path + f"/{segment(row['delivery_id'])}/resolve"
        version = row["state_version"]
        proof = {"session_id": self.sid, "expected_state_version": version,
                 "resolution": "confirmed_stopped", "reason": "Provider verified execution stopped"}
        self.story.post(resolve, {**proof, "expected_state_version": version - 1}, status=409)
        self.story.post(resolve, {**proof, "resolution": "confirmed_not_sent"}, status=403)
        self.story.post(resolve, {**proof, "reason": " "}, status=400)
        self.story.post(resolve, proof, headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]},
                        status=403)
        self.assertEqual(self.story.request(lookup), [row])
        resolved = self.story.post(resolve, proof)
        self.assertEqual((resolved["status"], resolved["state_version"]), ("cancelled", version + 1))
        for view in (row, resolved):
            self.assertNotIn("content_preview", view)
            self.assertIsNone(view["run_id"])
            for marker in ("[State Machine Run Result]", "workflow", "private-cancellation", proof["reason"]):
                self.assertNotIn(marker, json.dumps(view))
        self.story.post(resolve, proof, status=409)
        self.story.request(lookup, status=403)
        [(metadata, expiry)] = self.db.execute(
            "SELECT transport_context_json,expire_at_ms FROM bcs_message_deliveries WHERE source_message_id=?",
            (self.key,)).fetchall()
        self.assertIsNone(expiry)
        audit = json.loads(metadata)["manual_resolution"]
        self.assertEqual(audit["actor_id"], "human_001")
        self.assertEqual(audit["previous_state_version"], version)
        self.assertEqual(audit["resolution"], proof["resolution"])
        self.assertEqual(audit["reason"], proof["reason"])
        self.assertGreater(audit["resolved_at_ms"], 0)

        def sends():
            return [r for r in self.story.captured() if r["body"].get("method") == "chat.send"
                    and r["body"]["to_bot"]["provider_bot_ref"] == self.story.driver["provider_bot_ref"]]
        resumed = []
        for index in (1, 2):
            request = self.story.wait("manager resumes", sends, lambda rows: len(rows) > index)[index]
            sid = request["body"]["session_id"]
            self.assertIn(f"continue-{sid}", json.dumps(request["body"]["message"]))
            resumed.append(sid)
            self.story.callback(request, self.story.driver, "done")
        self.assertCountEqual(resumed, [self.sid, other])
        self.assertEqual(len(sends()), 3)
        self.check_terminal("aborted")

    def test_capacity_recovery(self):
        self.begin(bot_only=True)
        # Fill the manager's one-slot queue using a different Chat in this group.
        policy = self.story.test_policy
        policy["bots"][self.manager]["max_queued"] = 1
        policy["pause_dispatch"] = True
        self.story.replace_policy(policy)
        [(other,)] = self.db.execute(
            "SELECT session_id FROM bcs_group_sessions WHERE group_id=? AND session_id<>?",
            (self.story.groups[-1], self.sid)).fetchall()
        self.story.post(f"/sessions/{other}/chat", {"message": "queue filler"})
        self.story.wait("manager queue full", lambda: self.db.execute(
            "SELECT count(*) FROM bcs_message_deliveries WHERE session_id=? AND target_bot_id=? "
            "AND kind='send' AND status='queued'", (other, self.manager)).fetchone()[0], lambda n: n == 1)
        self.cancel("private-cancellation")
        self.check_terminal("aborted")
        self.assertEqual(self.checkpoints()[0][1], "pending")
        self.assertGreater(self.progress()["next_attempt_at_ms"], 0)
        self.assertFalse(self.deliveries())
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_id=?", (self.key,)).fetchall())
        policy["pause_dispatch"] = False
        self.story.replace_policy(policy)
        filler = self.story.wait("drain manager queue", lambda: [
            r for r in self.story.captured() if r["body"].get("session_id") == other
            and r["body"].get("method") == "chat.send"
            and r["body"]["to_bot"]["provider_bot_ref"] == self.story.driver["provider_bot_ref"]], bool)
        self.story.callback(filler[0], self.story.driver, "drained")
        self.check_private_result("aborted", "user_aborted")

    def interrupt_handoff(self, *, before_admission=False, player_error=False):
        # Restrict fault injection to the temporary database created by this test.
        with closing(sqlite3.connect(self.work / "bcs.db")) as db:
            if before_admission:
                db.execute("""
                    CREATE TRIGGER interrupt_result BEFORE INSERT ON bcs_messages
                    WHEN NEW.message_type = 'run_result'
                    BEGIN SELECT RAISE(ABORT, 'injected admission failure'); END
                """)
            else:
                db.execute("""
                    CREATE TRIGGER interrupt_result BEFORE UPDATE ON bcs_collaboration_delivery_checkpoints
                    WHEN NEW.operation_kind = 'run_result' AND NEW.status = 'delivered'
                    BEGIN SELECT RAISE(ABORT, 'injected lost acknowledgement'); END
                """)
        if player_error:
            self.fail_task(self.first, self.story.observer, status=500)
            self.check_terminal("failed")
        else:
            self.cancel("private-cancellation", status=500)
            self.check_terminal("aborted")
        self.assertEqual(self.checkpoints()[0][1], "pending")

    def restart(self, *, managed):
        self.story.replace_policy(self.story.test_policy if managed else self.story.original_policy)
        self.server.kill()
        self.server.wait(timeout=5)
        with closing(sqlite3.connect(self.work / "bcs.db")) as db:
            db.execute("DROP TRIGGER interrupt_result")
        self.start_server()
        current = self.story.request("/admin/message-delivery/policy")["policy"]
        self.assertEqual(current["flow_enabled"]["group"], managed)

    def test_restart_before_admission(self):
        self.begin(bot_only=True)
        self.interrupt_handoff(before_admission=True)
        self.assertEqual(self.progress()["path"], "managed")
        self.assertFalse(self.deliveries() or self.sends(self.story.driver))
        self.assertFalse(self.db.execute("SELECT 1 FROM bcs_messages WHERE message_id=?", (self.key,)).fetchall())
        self.restart(managed=False)
        self.check_private_result("aborted", "user_aborted")

    def test_restart_after_admission(self):
        self.begin(bot_only=True)
        self.interrupt_handoff()
        self.assertEqual(self.progress()["path"], "managed")
        self.complete_send(self.next_send(self.story.driver))
        self.assertEqual(self.checkpoints()[0][1], "pending")
        self.restart(managed=False)
        self.check_private_result("aborted", "user_aborted")

    def test_restart_after_direct_send(self):
        self.begin(bot_only=True)
        self.story.replace_policy(self.story.original_policy)
        self.interrupt_handoff()
        self.assertEqual(self.progress()["path"], "direct")
        self.assertTrue(self.progress()["sending"])
        first = self.next_send(self.story.driver)
        self.assertIn(self.run_id, json.dumps(first["body"]["message"]))
        self.restart(managed=True)
        self.story.wait("uncertain direct Send", self.checkpoints, lambda rows: rows[0][1] == "unknown")
        self.assertFalse(self.deliveries())
        self.assertEqual(len(self.sends(self.story.driver)), 1)
        self.check_terminal("aborted")

    def check_private_context(self, *, rebind):
        self.begin()
        self.queue_private_result(self.story.groups[-1], self.story.observer["bot_uuid"], self.run_id,
                                  lambda: self.fail_task(self.first, self.story.observer), rebind)
        notice = self.next_send(self.story.driver)
        self.check_private_body(notice["body"], self.run_id)
        self.story.callback(notice, self.story.driver, "received")
        ordinary = self.next_send(self.story.driver, index=1)
        self.check_ordinary_body(ordinary["body"])
        self.story.callback(ordinary, self.story.driver, "done")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions for the fixture helpers")
    unittest.main(verbosity=2)
