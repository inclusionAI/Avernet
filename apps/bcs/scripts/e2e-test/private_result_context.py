"""Test private Run results alongside public chat in the manager's delivery queue."""

import json

from websockets.sync.client import connect

from fixed_loop_story import segment


class PrivateResultContext:
    def test_result_skips_pending_context(self):
        self.check_private_context(rebind=False)

    def test_result_skips_rebound_context(self):
        self.check_private_context(rebind=True)

    def send_history(self, group, other):
        # Use the Workbench protocol to send an image addressed to another player.
        url = self.story.args.base_url
        session = {"group_id": group, "session_id": self.sid}
        send = {**session, "bot_id": "human_001", "message": "history-marker", "mentions": [other],
                "attachments": [{"attachment_id": "history-image", "type": "image",
                                 "file_name": "history.png", "url": url + "/history.png"}]}
        with connect(url.replace("http:", "ws:") + "/ws", additional_headers={"X-Mock-User-Id": "001"},
                     proxy=None, open_timeout=5, close_timeout=2) as ws:
            for method, params in (("connect", session), ("chat.send", send)):
                ws.send(json.dumps({"type": "req", "method": method, "id": method, "params": params}))
                for _ in range(24):
                    frame = json.loads(ws.recv(timeout=5))
                    if frame.get("id") == method:
                        self.assertTrue(frame.get("ok"), frame.get("error"))
                        break
                else:
                    self.fail(f"missing Workbench response to {method}")

    def queue_private_result(self, group, other, run, fail_player, rebind):
        policy = self.story.request("/admin/message-delivery/policy")["policy"]
        policy["pause_dispatch"] = True
        self.story.replace_policy(policy)
        self.send_history(group, other)

        def context():
            return self.db.execute(
                "SELECT status,bound_to_delivery_id FROM bcs_message_deliveries "
                "WHERE session_id=? AND target_bot_id=? AND kind='inject'", (self.sid, self.manager)).fetchall()

        self.assertEqual(context(), [("pending_context", None)])
        chat = f"/sessions/{self.sid}/chat"
        if rebind:
            self.story.post(chat, {"message": "cancelled-marker"})
            [(source, delivery)] = self.db.execute(
                "SELECT source_message_id,delivery_id FROM bcs_message_deliveries "
                "WHERE session_id=? AND target_bot_id=? AND kind='send' AND status='queued'",
                (self.sid, self.manager)).fetchall()
            self.assertEqual(context(), [("bound", delivery)])
        fail_player()
        self.story.wait("private Send queued", lambda: self.db.execute(
            "SELECT status FROM bcs_message_deliveries WHERE source_message_id=? AND target_bot_id=?",
            ("run-result:" + run, self.manager)).fetchone(), lambda row: row == ("queued",))
        self.story.post(chat, {"message": "ordinary-marker"})
        if rebind:
            # The private result is next in the queue when the original carrier is cancelled.
            self.story.post(f"/openapi/v1/collaboration/messages/{segment(source)}/deliveries/"
                            f"{segment(delivery)}/cancel", {"session_id": self.sid})
        policy["pause_dispatch"] = False
        self.story.replace_policy(policy)

    def check_private_body(self, params, run):
        [block] = params["message"]["content"]
        body = block["text"].split("\n\n[消息内容]\n", 1)[-1].removeprefix("[from:BCS State Machine]")
        lines = body.splitlines()
        self.assertEqual(lines[0], "[State Machine Run Result]")
        self.assertEqual(len(lines), 2)
        result = json.loads(lines[1])
        self.assertEqual((result["run_id"], result["status"], result["reason"], result["node_id"]),
                         (run, "failed", "node_failed", "speak_1"))
        self.assertFalse(params.get("attachments"))
        return body

    def check_ordinary_body(self, params):
        [block] = params["message"]["content"]
        self.assertIn("history-marker", block["text"])
        self.assertIn("ordinary-marker", block["text"])
        self.assertNotIn("cancelled-marker", block["text"])
        self.assertEqual([a["attachment_id"] for a in params["attachments"]], ["history-image"])
