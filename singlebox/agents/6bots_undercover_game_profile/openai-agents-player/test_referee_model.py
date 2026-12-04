import http.client
import json
import shlex
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from referee_turn import SCRIPT
from table_gateway import TableGateway
from test_referee_turn import HUMAN, MANAGER, SID, receipt, turn
from test_table_gateway import request, serving


class Choices(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.auth = self.headers.get("Authorization")
        self.server.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        choice = self.server.choice
        if isinstance(choice, list):
            choice = choice[min(len(self.server.calls) - 1, len(choice) - 1)]
        content = json.dumps({"action": choice})
        data = json.dumps({"choices": [{"finish_reason": "stop", "message": {"content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ModelRefereeTest(unittest.TestCase):
    def exercise(self, data, choice):
        provider = ThreadingHTTPServer(("127.0.0.1", 0), Choices)
        provider.calls, provider.choice = [], choice
        with serving(provider) as upstream, serving(TableGateway(0, f"http://127.0.0.1:{upstream}/v1", 2)) as local:
            status, wire, _ = request(local, "/referee-model/v1/chat/completions", json.dumps(data).encode())
        return status, wire, provider.calls

    def test_model_can_wait_or_query_on_same_delivery(self):
        for choice in ("wait", "status"):
            with self.subTest(choice=choice):
                status, wire, calls = self.exercise(turn(), choice)
                self.assertEqual(status, 200)
                self.assertEqual(len(calls), 1)
                self.assertNotIn("tools", calls[0])
                msg = json.loads(wire)["choices"][0]["message"]
                if choice == "status":
                    args = json.loads(msg["tool_calls"][0]["function"]["arguments"])
                    self.assertEqual(args["command"], f"python3 {SCRIPT} status --session {SID}")
                else:
                    self.assertNotIn("tool_calls", msg)
                    self.assertEqual(msg["content"], "NO_REPLY")

    def test_same_begin_receipt_distinguishes_the_lobby_from_a_human_start(self):
        roster = ["init", "--session", SID, "--referee-uuid", MANAGER, "--human", HUMAN, "--bot", "测试玩家"]
        result = {"referee_uuid": MANAGER, "human_present": True, "human_actor_id": HUMAN,
                  "init_command": shlex.join(["uc", *roster]),
                  "next_action": "说开场白，请人类回一句「开始」。**这一步不 init**——他可能还想先问问规则。"}
        for start, source, choice in ((False, "created", "publish"), (True, "start", "init")):
            with self.subTest(source=source):
                data = turn() if start else turn("bcs-system-message", "已创建会话")
                receipt(data, ["begin", "--session", SID, "--referee-uuid", MANAGER], result)
                status, wire, calls = self.exercise(data, choice)
                self.assertEqual(status, 200)
                self.assertEqual(len(calls), 1)
                seen = json.loads(calls[0]["messages"][-1]["content"])
                self.assertEqual(seen, {"source": source, "last": "begin", "human_present": True})
                self.assertNotIn("next_action", json.dumps(calls))
                msg = json.loads(wire)["choices"][0]["message"]
                if start:
                    cmd = json.loads(msg["tool_calls"][0]["function"]["arguments"])["command"]
                    self.assertEqual(shlex.split(cmd), ["python3", SCRIPT, *roster])
                else:
                    self.assertIn("开始", msg["content"])
                    self.assertNotIn("tool_calls", msg)

    def test_deal_uses_real_selection_and_does_not_send_private_values(self):
        args = ["init", "--session", SID, "--human", HUMAN]
        data = receipt(turn(), args, {"phase": "AWAIT_START", "referee_uuid": MANAGER, "human_seat": 4, "human_word": "私密词123"})
        data["stream"] = True
        status, wire, calls = self.exercise(data, "open-round")
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 1)
        outgoing = json.dumps(calls, ensure_ascii=False)
        self.assertNotIn("私密词123", outgoing)
        self.assertNotIn(SID, outgoing)
        self.assertLess(wire.index("私密词123".encode()), wire.index(b"open-round"))
        self.assertTrue(wire.endswith(b"data: [DONE]\n\n"))

    def test_wrong_action_does_not_run_or_receive_the_correct_answer(self):
        status, wire, calls = self.exercise(turn(), "reveal")
        self.assertEqual(status, 422)
        self.assertNotIn(b"tool_calls", wire)
        self.assertEqual(len(calls), 2)

    def test_model_can_revise_a_denied_choice_without_being_given_the_answer(self):
        status, wire, calls = self.exercise(turn(), ["reveal", "status"])
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["response_format"], calls[1]["response_format"])
        note = calls[1]["messages"][-1]["content"]
        self.assertIn("reveal", note)
        self.assertNotIn("status", note)
        cmd = json.loads(json.loads(wire)["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(cmd["command"], f"python3 {SCRIPT} status --session {SID}")

    def test_anonymous_local_provider_is_explicit_and_never_gets_a_synthetic_key(self):
        with self.assertRaises(ValueError):
            TableGateway(0, "https://provider.example/v1", 2, local_no_auth=True)
        provider = ThreadingHTTPServer(("127.0.0.1", 0), Choices)
        provider.calls, provider.choice = [], "status"
        with serving(provider) as upstream:
            url = f"http://127.0.0.1:{upstream}/v1"
            for allowed in (False, True):
                with serving(TableGateway(0, url, 2, local_no_auth=allowed)) as port:
                    client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        client.request("POST", "/referee-model/v1/chat/completions", json.dumps(turn()))
                        response = client.getresponse()
                        self.assertEqual(response.status, 200 if allowed else 401)
                        response.read()
                    finally:
                        client.close()
        self.assertEqual(len(provider.calls), 1)
        self.assertIsNone(provider.auth)

    def test_stock_text_player_has_no_tools_and_preserves_role_messages(self):
        data = {"model": "fixture", "messages": [{"role": "user", "content": "发言"}],
                "tools": [{"type": "function", "function": {"name": "bcs_route"}}],
                "tool_choice": "auto", "parallel_tool_calls": True}
        provider = ThreadingHTTPServer(("127.0.0.1", 0), Choices)
        provider.calls, provider.choice = [], "wait"
        with serving(provider) as upstream, serving(TableGateway(0, f"http://127.0.0.1:{upstream}/v1", 2)) as port:
            status, _, _ = request(port, "/text-player/v1/chat/completions", json.dumps(data).encode())
            self.assertEqual(status, 200)
            status, _, _ = request(port, "/v1/chat/completions", json.dumps(data).encode())
            self.assertEqual(status, 200)
        self.assertEqual(provider.calls[0], {"messages": data["messages"], "model": "fixture",
                                           "reasoning_effort": "none"})
        self.assertEqual(provider.calls[1], data)

    def test_no_tool_turn_preserves_the_requested_provider_behavior(self):
        for choice in ("none", "required", {"type": "function", "function": {"name": "read"}}):
            with self.subTest(choice=choice):
                data = turn()
                data["tool_choice"] = choice
                status, _, calls = self.exercise(data, "status")
                self.assertEqual(status, 200)
                self.assertEqual(calls, [data])

    def test_foreign_receipt_does_not_authorize_a_turn(self):
        data = receipt(turn(), ["init", "--session", SID, "--human", HUMAN],
                       {"phase": "AWAIT_START", "human_seat": 4, "human_word": "private", "referee_uuid": MANAGER})
        data["messages"][-1]["tool_call_id"] = "another-attempt"
        status, wire, calls = self.exercise(data, "open-round")
        self.assertEqual(status, 422)
        self.assertNotIn(b"tool_calls", wire)
        self.assertFalse(calls)
