"""Restart isolated BCS beyond the original 90-second Run result deadline."""

import json
import os
import sqlite3
import time
from contextlib import closing


OFFLINE_SECONDS = 91


class RunResultExpiry:
    def interrupt_before_queue(self, *, player_error=False):
        self.begin(bot_only=True)
        self.interrupt_handoff(before_admission=True, player_error=player_error)
        self.assertEqual(self.progress()["path"], "managed")
        self.assertFalse(self.progress()["sending"])
        self.assert_no_notice()

    def assert_no_notice(self):
        self.assertFalse(self.deliveries() or self.sends(self.story.driver))
        self.assertFalse(self.db.execute(
            "SELECT 1 FROM bcs_messages WHERE session_id=? AND message_type='run_result'",
            (self.sid,)).fetchall())

    def restart_after_deadline(self, expected):
        self.server.kill()
        self.server.wait(timeout=5)
        self.assertEqual(self.checkpoints()[0][1], "pending")
        real_time = os.getenv("BCS_RUN_RESULT_REAL_TIME") == "1"
        age_ms = OFFLINE_SECONDS * 1000
        with closing(sqlite3.connect(self.work / "bcs.db")) as db, db:
            db.execute("DROP TRIGGER interrupt_result")
            if not real_time:
                # In the stopped fixture, the checkpoint, its payload and any admitted
                # message must retain the same creation time for reconciliation.
                changed = db.execute("""
                    UPDATE bcs_collaboration_delivery_checkpoints
                    SET created_at_ms=created_at_ms-:age,
                        payload_json=json_set(payload_json, '$.created_at_ms', created_at_ms-:age),
                        lease_until_ms=lease_until_ms-:age,
                        progress_json=json_set(progress_json, '$.next_attempt_at_ms',
                            max(0, json_extract(progress_json, '$.next_attempt_at_ms')-:age))
                    WHERE operation_key=:key AND operation_kind='run_result' AND status='pending'
                """, {"age": age_ms, "key": self.key})
                self.assertEqual(changed.rowcount, 1)
                db.execute("UPDATE bcs_messages SET created_at=created_at-? "
                           "WHERE message_id=? AND message_type='run_result'", (age_ms, self.key))
        if real_time:
            time.sleep(OFFLINE_SECONDS)
        created = json.loads(self.checkpoints()[0][2])["created_at_ms"]
        self.assertGreaterEqual(int(time.time() * 1000) - created, age_ms)
        self.start_server()
        rows = self.story.wait("Run result recovery", self.checkpoints, lambda rows: rows[0][1] != "pending")
        self.assertEqual([(key, status) for key, status, _ in rows], [(self.key, expected)])
        self.assertEqual(self.db.execute(
            "SELECT run_id FROM bcs_state_machine_runs WHERE session_id=?", (self.sid,)).fetchall(),
            [(self.run_id,)])

    def test_expired_managed_cancel(self):
        self.interrupt_before_queue()
        self.restart_after_deadline("delivered")
        self.check_private_result("aborted", "user_aborted")

    def test_expired_managed_failure(self):
        self.interrupt_before_queue(player_error=True)
        self.restart_after_deadline("delivered")
        self.check_private_result("failed", "node_failed", "speak_1", 0)

    def test_expired_managed_closed_session(self):
        self.interrupt_before_queue()
        self.story.post(f"/sessions/{self.sid}/complete", {"output": {"summary": "closed"}},
                        headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]})
        self.restart_after_deadline("skipped")
        self.assert_no_notice()

    def test_expired_managed_muted_creator(self):
        self.interrupt_before_queue()
        response = self.story.request(f"/groups/{self.story.groups[-1]}/participants/{self.manager}/mode",
            {"mode": "muted"}, method="PUT",
            headers={"Authorization": "Bearer " + self.story.driver["bot_runtime_token"]})
        self.assertEqual(response["data"]["mode"], "muted")
        self.restart_after_deadline("skipped")
        self.assert_no_notice()

    def test_expired_managed_already_admitted(self):
        self.begin(bot_only=True)
        self.interrupt_handoff()
        self.complete_send(self.next_send(self.story.driver))
        [(delivery,)] = self.db.execute(
            "SELECT delivery_id FROM bcs_message_deliveries WHERE source_message_id=?", (self.key,)).fetchall()
        self.restart_after_deadline("delivered")
        self.assertEqual(self.progress()["delivery_id"], delivery)
        self.check_private_result("aborted", "user_aborted")
