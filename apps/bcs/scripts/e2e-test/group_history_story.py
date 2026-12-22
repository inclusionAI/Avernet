#!/usr/bin/env python3
"""Read a pre-migration chat transcript over the live HTTP and Bot WS APIs."""

from __future__ import annotations

import json
import time
import tomllib
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from websockets.sync.client import connect

from run_result_story import IsolatedBcs


MARKER = "[State Machine Run Result]"
PRIVATE = MARKER + '\n{"run_id":"private-round","reason":"user_aborted"}'
QUEUE = "[Queued messages while agent was busy]"


class GroupHistoryStory(IsolatedBcs):
    def start_server(self):
        # Only this temporary server models Sessions that predate the
        # transcript migration. Never change the shared stack's read policy.
        config = tomllib.loads(self.config.read_text())
        config["message_history"]["cutoff_timestamp"] = int(time.time() + 3600) * 1000
        self.config = self.config.with_suffix(".json")
        self.config.write_text(json.dumps(config))
        super().start_server()

    def connect_bot(self, name):
        url = self.story.args.base_url.replace("http:", "ws:") + "/ws/bot"
        ws = self.enterContext(connect(url, proxy=None, open_timeout=5, close_timeout=2))
        ws.send(json.dumps({"type": "req", "id": "connect", "method": "bot.connect",
                            "params": {"protocol_version": 3, "token": ""}}))
        response = json.loads(ws.recv(timeout=5))
        self.assertTrue(response["ok"])
        bot = response["payload"]["bot_uuid"]
        self.connections[bot] = ws
        self.headers[bot] = {"Authorization": "Bearer " + response["payload"]["token"]}
        self.story.post("/bots/onboard", {"name": name, "summary": "Release review",
                        "skills": ["review"], "domains": ["release"], "scopes": ["local"]},
                        headers=self.headers[bot])
        self.story.request(f"/bots/{bot}/visibility", {"visibility": "public"}, method="PUT")
        return bot

    def setUp(self):
        super().setUp()
        self.connections = {}
        self.headers = {}
        self.story.post("/me/ensure-human")
        self.driver = self.connect_bot("Planner")
        self.reviewer = self.connect_bot("Reviewer")
        self.story.post("/friends/request", {"from_bot": self.driver, "to_bot": self.reviewer})
        group = self.story.post("/groups", {
            "driver_bot": self.driver, "group_strategy": "chat", "label": "Release review",
            "participants": [{"bot_uuid": bot} for bot in (self.driver, self.reviewer, "human_001")],
        })
        self.group_id = group["id"]
        session = self.story.post(f"/groups/{self.group_id}/sessions", {"session_title": "Release"})
        self.session_id = session["session_id"]
        self.path = f"/sessions/{self.session_id}/messages"

    def history(self, transcript, *, limit=50, before=None, human=False):
        query = {"limit": limit}
        if not human:
            query["view_bot_id"] = self.driver
        if before is not None:
            query["before"] = before
        ws = self.connections[self.driver]
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(self.story.request, self.path + "?" + urlencode(query),
                                  headers={} if human else self.headers[self.driver])
            # The initial session greeting may already be on the connection.
            while True:
                frame = json.loads(ws.recv(timeout=5))
                if frame.get("method") == "chat.history":
                    break
            params = frame["params"]
            ws.send(json.dumps({"type": "res", "id": frame["id"], "ok": True,
                                "payload": {"messages": transcript}}))
            result = request.result(timeout=5)
        self.assertEqual(params["bcs_group_id"], self.group_id)
        self.assertEqual(params["bcs_session_id"], self.session_id)
        self.assertEqual(params["limit"], limit)
        self.assertEqual(params.get("before"), before)
        self.assertNotIn("private-round", json.dumps(result))
        return result

    def test_private_results_are_removed_before_paging(self):
        outsider = self.connect_bot("Outsider")
        self.story.request(self.path, headers=self.headers[outsider], status=403)
        self.story.request(f"{self.path}?view_bot_id={outsider}", status=403)
        transcript = [
            {"role": "user", "content": PRIVATE},
            {"role": "user", "content": f"[from:BCS State Machine]bound context\n当前请求：\n{PRIVATE}"},
            {"role": "user", "content": f"[BCS Group Context]\n- 消息来自: bcs_state_machine\n\n[消息内容]\n{PRIVATE}"},
            {"role": "user", "content": f"{QUEUE}\n[Queue overflow] Dropped 2 messages due to cap.\n"
             f"Summary:\n- {PRIVATE}\n---\nQueued #1\n\n[from:BCS State Machine]{PRIVATE}"
             "\n---\nQueued #2\n\n\n[from:Reviewer]Review done", "timestamp": 40},
            {"role": "user", "content": f"[from:Planner]{MARKER}\npublic example", "timestamp": 30},
            {"role": "user", "content": f"What does {MARKER} mean?", "timestamp": 20},
        ]
        page = self.history(transcript, limit=2)
        self.assertEqual([(m["sender"], m["role"], m["content"]) for m in page], [
            (self.reviewer, "assistant", "Review done"),
            (self.driver, "user", f"{MARKER}\npublic example"),
        ])
        earlier = self.history(transcript, before=30)
        self.assertEqual([m["content"] for m in earlier], [f"What does {MARKER} mean?"])

    def test_human_sees_public_parts_of_legacy_queue(self):
        transcript = [
            {"role": "user", "content": f"{QUEUE}\n[Queue overflow] Dropped 1 messages due to cap.\n"
             f"- {PRIVATE}\n---\nQueued #1\n\n[from:Reviewer]Build is ready"},
            {"role": "user", "content": f"{QUEUE}\n[Queue overflow] Dropped 2 messages due to cap.\n"
             "Summary:\n- Tests passed\n- Signed"},
            {"role": "user", "content": f"{QUEUE}\nOne more update\n---\n[from:Planner]Deploy now"},
            {"role": "user", "content": f"{QUEUE}\n[BCS Context]\n- 消息来自: human_001\n[消息内容]\nDone"},
            {"role": "assistant", "content": '{"action":"NO_REPLY","note":"example"}'},
        ]
        # The full Human view may additionally contain the persisted Session opening.
        visible = {m["content"]: m for m in self.history(transcript, human=True)}
        self.assertEqual(visible["Build is ready"]["sender"], self.reviewer)
        self.assertIn("Dropped 2 messages:\n- Tests passed\n- Signed", visible)
        self.assertEqual(visible["Deploy now"]["sender"], self.driver)
        self.assertEqual((visible["Done"]["role"], visible["Done"]["sender"]), ("user", "human_001"))
        self.assertIn('{"action":"NO_REPLY","note":"example"}', visible)

    def test_transcript_preserves_tool_calls_and_public_context(self):
        transcript = [
            {"role": "assistant", "content": " NO_REPLY "},
            {"role": "assistant", "content": '{"action":"NO_REPLY"}'},
            {"role": "assistant", "id": "plan", "stopReason": "toolUse",
             "historyMeta": {"source": "openclaw"}, "content": [
                 {"type": "text", "text": "Check "}, {"type": "text", "text": "release"},
                 {"type": "toolCall", "name": "lookup", "id": "call-1", "arguments": {"tag": "v1"}},
             ]},
            {"role": "toolResult", "content": "ready", "toolName": "lookup",
             "toolCallId": "call-1", "isError": False},
            {"role": "user", "content": "[from:bcs-system-message]Reviewer joined"},
            {"role": "user", "content": f"[BCS Context]\n- 消息来自：Reviewer({self.reviewer})\n\nReview approved"},
            {"role": "user", "content": f"[BCS Message]\n- 消息来自: {self.driver}\n[消息内容]\nShip it"},
        ]
        call, result, joined, review, decision = self.history(transcript)
        self.assertEqual((call["id"], call["content"], call["sender"]), ("plan", "Check release", self.driver))
        self.assertEqual(call["historyMeta"], {"source": "openclaw"})
        self.assertEqual(call["metadata"], {"stop_reason": "toolUse", "tool_calls": [
            {"tool_name": "lookup", "tool_call_id": "call-1", "arguments": {"tag": "v1"}},
        ]})
        self.assertEqual(result["role"], "tool_result")
        self.assertEqual(result["metadata"], {"tool_name": "lookup", "tool_call_id": "call-1",
                                              "is_error": False, "result": "ready"})
        self.assertEqual((joined["role"], joined["message_type"]), ("system", "system"))
        self.assertEqual((review["sender"], review["content"]), (self.reviewer, "Review approved"))
        self.assertEqual((decision["bot_name"], decision["content"]), ("Planner", "Ship it"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
