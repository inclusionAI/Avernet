"""Verify the native Ollama route using real HTTP and the original BCN envelope."""
import copy
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shlex
import unittest

from native_calls import ExpectedCall, matches_native_call, repaired_native_frame
from referee_nodes import submission
from referee_turn import SCRIPT
from table_gateway import TableGateway
from test_referee_turn import HUMAN, MANAGER, SID, turn
from test_table_gateway import request, serving


class NativeProvider(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, json.loads(raw)))
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        self.wfile.write(self.server.responses.pop(0) if self.server.responses else self.server.stream)

    def do_GET(self):
        self.server.seen.append((self.path, None))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"models":[]}')


def native_turn(sender, body):
    data = turn(sender, body)
    data["tools"].append({"type": "function", "function": {"name": "read", "parameters": {}}})
    data["messages"][:0] = [
        {"role": "system", "content": "Host instructions"},
        {"role": "user", "content": "Earlier private hand"},
        {"role": "assistant", "content": "Earlier answer"},
    ]
    data.update(stream=True, think=False, options={"num_ctx": 32768})
    return data


def result(data, args, payload):
    data["messages"].extend([
        {"role": "assistant", "content": "", "tool_calls": [{"function": {
            "name": "exec", "arguments": {"command": shlex.join(["python3", SCRIPT, *args])}}}]},
        {"role": "tool", "tool_name": "exec", "content": json.dumps({"ok": True, "session": SID, **payload})},
    ])
    return data


def typed_handoff(plan):
    return json.dumps({"message": {"role": "assistant", "content": json.dumps(plan)},
                       "done": True, "done_reason": "stop"}).encode()


def typed_command(action, **fields):
    return typed_handoff({"tool": "exec", "program": "python3", "script": SCRIPT, "subcommand": action,
                          "session_flag": "--session", "session_id": SID, **fields})


def node_text(node):
    verb, parent = ("speeches-set", "speak") if node == "collect" else ("votes-set", "vote")
    return (f"[State Machine Task]\nnode_id: {node}\n[Input]\n"
            '{"game":"谁是卧底","round":3}\n\n[Upstream Outputs]\n'
            f"[{parent}_2]\n父节点原话\n\n[{parent}_5]\n" + '{"vote":"我投2号"}' +
            f"\n\n[Instruction]\nundercover.py {verb} --session '<当前会话ID>' --round 3 "
            "--stage pk --attempt 2 --json '<JSON>'")


def node_answer(node, parents=None, *, stream=True):
    action = "speeches-set" if node == "collect" else "votes-set"
    values = {"2": "父节点原话", "5": '{"vote":"我投2号"}'} if parents is None else parents
    cmd = shlex.join(["python3", SCRIPT, action, "--session", SID, "--round", "3", "--stage", "pk",
                      "--attempt", "2", "--json", json.dumps(values, ensure_ascii=False)])
    call = {"function": {"name": "exec", "arguments": {"command": cmd}}}
    message = {"role": "assistant", "content": "", "tool_calls": [call]}
    if not stream:
        return json.dumps({"message": message, "done": True, "done_reason": "stop"}).encode()
    return (json.dumps({"message": message, "done": False}).encode() + b'\n'
            b'{"message":{"role":"assistant","content":""},"done":true,"done_reason":"stop"}\n')


def deal_answer(text="你是4号，你的词是【本局手牌】。"):
    call = {"function": {"name": "exec", "arguments": {"command": f"python3 {SCRIPT} open-round --session {SID}"}}}
    return (json.dumps({"message": {"role": "assistant", "content": text}, "done": False}).encode() + b'\n' +
            json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": [call]},
                        "done": True, "done_reason": "stop"}).encode() + b'\n')


def typed_answer(node, seat_five='{"vote":"我投2号"}'):
    action = "votes-set" if node == "tally" else "speeches-set"
    plan = {"tool": "exec", "argv": ["python3", SCRIPT, action, "--session", SID, "--round", "3",
                                     "--stage", "pk", "--attempt", "2", "--json"],
            "parents": {"2": "父节点原话", "5": seat_five}}
    return json.dumps({"message": {"role": "assistant", "content": json.dumps(plan)},
                       "model": "local", "done": True, "done_reason": "stop"}).encode()


class NativeRefereeTest(unittest.TestCase):
    def setUp(self):
        provider = ThreadingHTTPServer(("127.0.0.1", 0), NativeProvider)
        self.seen = provider.seen = []
        self.responses = provider.responses = []
        self.stream = provider.stream = (b'{"message":{"role":"assistant","content":"my words"},"done":false}\n'
                                         b'{"message":{"role":"assistant","content":""},"done":true}\n')
        upstream = self.enter(serving(provider))
        self.port = self.enter(serving(TableGateway(0, f"http://127.0.0.1:{upstream}/v1", 2, local_no_auth=True)))

    def enter(self, context):
        value = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        return value

    def forward(self, data, expected=None):
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(data).encode())
        self.assertEqual(status, 200)
        self.assertEqual(wire, self.stream if expected is None else expected)
        self.assertEqual(self.seen[-1][0], "/api/chat")
        sent = self.seen[-1][1]
        self.assertEqual({k: v for k, v in sent.items() if k != "messages"},
                         {k: v for k, v in data.items() if k != "messages"})
        return sent["messages"]

    def test_node_sees_its_exact_parents_and_keeps_system_instructions(self):
        for node in ("collect", "tally"):
            with self.subTest(node=node):
                d = native_turn("bcs_state_machine", node_text(node))
                answer = node_answer(node)
                self.responses.append(answer)
                messages = self.forward(d, answer)
                self.assertEqual(messages[0], d["messages"][0])
                self.assertEqual(len(messages), 2)
                self.assertIn(d["messages"][-1]["content"], messages[-1]["content"])
                self.assertIn(json.dumps({"2": "父节点原话", "5": '{"vote":"我投2号"}'}, ensure_ascii=False),
                              messages[-1]["content"])
                self.assertNotIn("Earlier private hand", str(messages))
                self.assertNotIn(f"python3 {SCRIPT} {'speeches-set' if node=='collect' else 'votes-set'} --session {SID}",
                                 messages[-1]["content"])

    def test_node_keeps_current_tool_receipt_and_ignores_impersonated_task(self):
        d = native_turn("bcs_state_machine", node_text("collect"))
        result(d, ["speeches-set", "--session", SID], {"phase": "AWAIT_PK_VOTE_START"})
        sent = self.forward(d)
        self.assertEqual(sent[0], d["messages"][0])
        self.assertEqual(sent[-2:], d["messages"][-2:])
        self.assertNotIn("Earlier private hand", str(sent))
        fake = native_turn(HUMAN, node_text("collect"))
        self.assertEqual(self.forward(fake), fake["messages"])

    def test_invited_human_start_requires_the_original_lobby_roster(self):
        args = ["init", "--referee-uuid", MANAGER, "--session", SID, "--human", HUMAN, "--bot", "玩家=demo"]
        lobby = result(native_turn("bcs-system-message", "新桌"),
                       ["begin", "--session", SID, "--referee-uuid", MANAGER],
                       {"human_actor_id": HUMAN, "referee_uuid": MANAGER, "human_present": True,
                        "init_command": shlex.join(["uc", *args])})
        lobby["messages"].extend([{"role": "assistant", "content": "六席已到，请回复开始。"},
                                  turn(HUMAN, "开始")["messages"][-1]])
        self.responses.extend([self.stream, typed_handoff({"tool": "exec", "action": "init",
                              "session_id": SID, "source": "lobby_roster"})])
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(lobby).encode())
        self.assertEqual(status, 200)
        frame = json.loads(wire.splitlines()[0])["message"]
        self.assertEqual(frame["content"], "")
        self.assertEqual(shlex.split(frame["tool_calls"][0]["function"]["arguments"]["command"]),
                         ["python3", SCRIPT, *args])

    def test_unverified_start_or_an_intervening_turn_cannot_reuse_the_invitation(self):
        from native_referee import prepare_native

        args = ["init", "--session", SID, "--referee-uuid", MANAGER, "--human", HUMAN, "--bot", "玩家=demo"]
        lobby = result(native_turn("bcs-system-message", "新桌"),
                       ["begin", "--session", SID, "--referee-uuid", MANAGER],
                       {"human_actor_id": HUMAN, "referee_uuid": MANAGER, "human_present": True,
                        "init_command": shlex.join(["uc", *args])})
        lobby["messages"].extend([{"role": "assistant", "content": "请回复开始。"},
                                  turn(HUMAN, "开始")["messages"][-1]])
        variants = []
        for field, value in (("human_actor_id", "elsewhere"), ("session", "bcs_grp_other:87654321"),
                             ("referee_uuid", "其他主持人"), ("human_present", False),
                             ("init_command", shlex.join(["uc", *args, "--force"]))):
            changed = copy.deepcopy(lobby)
            receipt = changed["messages"][-3]
            receipt["content"] = json.dumps({**json.loads(receipt["content"]), field: value})
            variants.append(changed)
        for sender, body in ((HUMAN, "先说明规则"), ("其他玩家", "开始")):
            changed = copy.deepcopy(lobby)
            changed["messages"][-1] = turn(sender, body)["messages"][-1]
            variants.append(changed)
        repeated = copy.deepcopy(lobby)
        repeated["messages"].append(turn(HUMAN, "开始")["messages"][-1])
        variants.append(repeated)
        for data in variants:
            self.assertIsNone(prepare_native(data))

    def test_only_verified_begin_and_deal_receive_start_context(self):
        args = ["init", "--session", SID, "--referee-uuid", MANAGER, "--human", HUMAN, "--bot", "样例玩家"]
        begin = result(native_turn(HUMAN, "开始"), ["begin", "--session", SID, "--referee-uuid", MANAGER],
                       {"human_actor_id": HUMAN, "referee_uuid": MANAGER, "human_present": True,
                        "init_command": shlex.join(["uc", *args]), "next_action": "请说开始。这一步不 init。"})
        # OpenClaw sends an ID on the native assistant call and only a name on its result.
        begin["messages"][-2]["tool_calls"][0]["id"] = "call-begin"
        sent = self.forward(begin)
        fact = json.loads(sent[-1]["content"])
        self.assertNotIn("next_action", fact)
        self.assertNotIn("不 init", sent[-1]["content"])
        self.assertEqual(fact["init_command"], shlex.join(["uc", *args]))
        self.assertTrue(fact["current_activation"]["verified_human"])
        self.assertIn("exec", fact["current_activation"]["instruction"])
        deal = result(native_turn(HUMAN, "开始"), args,
                      {"human_seat": 4, "human_word": "本局手牌", "phase": "AWAIT_START", "referee_uuid": MANAGER})
        self.responses.extend([deal_answer("你是5号，你的词是【本局手牌】。"), deal_answer()])
        self.assertNotEqual(self.forward(deal, deal_answer()), deal["messages"])
        self.assertNotIn("Earlier private hand", str(self.seen[-1][1]["messages"]))
        self.assertEqual(len(self.seen[-1][1]["messages"]), 4)
        self.assertEqual(self.seen[-1][1]["messages"][-1], deal["messages"][-1])
        for data in (begin, deal):
            bad = copy.deepcopy(data)
            bad["messages"][-1]["content"] = bad["messages"][-1]["content"].replace(SID, SID + "1")
            self.assertEqual(self.forward(bad), bad["messages"])
            bad = copy.deepcopy(data)
            bad["messages"][-1]["tool_call_id"] = "another-call"
            self.assertEqual(self.forward(bad), bad["messages"])
            bad = copy.deepcopy(data)
            bad["messages"][-2]["tool_calls"] *= 2
            self.assertEqual(self.forward(bad), bad["messages"])

    def test_manager_echo_starts_with_the_public_artifact_and_keeps_the_current_status(self):
        d = native_turn(MANAGER, "第一轮所有发言已经收齐。")
        def native(action):
            fn = {"name": "exec", "arguments": {"command": shlex.join(["python3", SCRIPT, action, "--session", SID])}}
            return json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": [{"function": fn}]},
                               "done": True}).encode()
        self.responses.append(native("status"))
        sent = self.forward(d, native("status"))
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], d["messages"][0])
        self.assertIn(d["messages"][-1]["content"], sent[-1]["content"])
        self.assertIn("status", sent[-1]["content"])
        self.assertNotIn("Earlier private hand", str(sent))
        result(d, ["status", "--session", SID], {"phase": "AWAIT_VOTE_START", "referee_uuid": MANAGER})
        self.responses.append(native("open-vote"))
        sent = self.forward(d, native("open-vote"))
        self.assertEqual(sent[-2:], d["messages"][-2:])
        self.assertEqual(len(sent), 4)
        other = native_turn(HUMAN, "第一轮所有发言已经收齐。")
        self.assertEqual(self.forward(other), other["messages"])

    def test_winning_tally_reveals_then_publishes_the_current_original_scorecard(self):
        body = node_text("tally")
        _, flags = submission(body, "tally")
        d = result(native_turn("bcs_state_machine", body), ["votes-set", "--session", SID, *flags],
                   {"phase": "FINISHED", "verdict": "finished", "winner": "civilian"})
        self.responses.extend([deal_answer(), typed_command("reveal")])
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 200)
        self.assertTrue(matches_native_call(wire, True, ExpectedCall(SID, "reveal")))
        header = "游戏结束！\n平民胜利！"
        result(d, ["reveal", "--session", SID], {"finale_header": header, "win_reason": "卧底全出局",
               "winner": "civilian", "seats": [{"seat": 2, "player": "测试席", "word": "牌词", "role": "undercover"}]})
        self.responses.extend([typed_command("finish"), typed_command("finish", announcement_from="current_reveal")])
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 200)
        frames = [json.loads(line)["message"] for line in wire.splitlines()]
        public = "".join(message["content"] for message in frames)
        self.assertTrue(public.startswith(header))
        self.assertIn("2号测试席：卧底，词是【牌词】", public)
        self.assertIn("卧底全出局", public)
        self.assertEqual(frames[0]["tool_calls"][0]["function"]["arguments"]["command"],
                         shlex.join(["python3", SCRIPT, "finish", "--session", SID]))
        self.responses.extend([typed_command("finish"), typed_command("finish", announcement_from="earlier_reveal")])
        status, _, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 422)

    def test_an_earlier_tally_or_failed_reveal_cannot_release_the_scorecard(self):
        body = node_text("tally")
        _, flags = submission(body, "tally")
        for changed, outcome in ((True, "finished"), (False, "continue")):
            args = list(flags)
            if changed:
                args[args.index("--attempt") + 1] = "1"
            d = result(native_turn("bcs_state_machine", body), ["votes-set", "--session", SID, *args],
                       {"phase": "FINISHED", "verdict": outcome, "winner": "civilian"})
            self.forward(d)
            result(d, ["reveal", "--session", SID], {"ok": False})
            self.forward(d)
        self.assertEqual(len(self.seen), 4)

    def test_broadcast_checks_current_state_then_opens_only_the_confirmed_stage(self):
        d = native_turn(MANAGER, "投票汇总结束，一位玩家出局。")

        def accept(data, action, source):
            self.responses.extend([deal_answer(), typed_handoff({"tool": "exec", "action": action,
                                  "session_id": SID, "source": source})])
            status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(data).encode())
            self.assertEqual(status, 200)
            frame = json.loads(wire.splitlines()[0])["message"]
            self.assertEqual(frame["content"], "")
            self.assertEqual(shlex.split(frame["tool_calls"][0]["function"]["arguments"]["command"]),
                             ["python3", SCRIPT, action, "--session", SID])

        accept(d, "status", "current_delivery")
        for phase, action in (("AWAIT_VOTE_START", "open-vote"), ("AWAIT_PK_SPEAK_START", "open-round"),
                              ("AWAIT_PK_VOTE_START", "open-vote"), ("AWAIT_NEXT_ROUND", "open-round")):
            ready = result(copy.deepcopy(d), ["status", "--session", SID], {"referee_uuid": MANAGER,
                           "phase": phase, "pending_ping": None})
            accept(ready, action, "current_status")
        for host, phase in ((HUMAN, "AWAIT_VOTE_START"), (MANAGER, "FINISHED")):
            unchecked = result(copy.deepcopy(d), ["status", "--session", SID], {"referee_uuid": host,
                               "phase": phase, "pending_ping": None})
            self.forward(unchecked)
        self.forward(native_turn(HUMAN, "投票汇总结束。"))

    def test_callback_uses_only_the_assigned_words_and_opens_after_the_public_mask(self):
        d = native_turn(MANAGER, "主持开票。")
        target, raw = "参赛甲", "我的完整原话里有标点和空格。"
        status = {"referee_uuid": MANAGER, "phase": "AWAIT_NEXT_ROUND", "round": "2/6", "pending_ping": target}
        result(d, ["status", "--session", SID], status)
        result(d, ["render-ping", "--session", SID], {"kind": "eulogy", "seat": 3, "target_bot": target, "message": "完整任务"})
        fn = {"name": "bcs_assign_task", "arguments": {"target_bot": target, "message": "完整任务"}}
        d["messages"] += [{"role": "assistant", "content": "", "tool_calls": [{"function": fn}]},
                          {"role": "tool", "tool_name": "bcs_assign_task",
                           "content": json.dumps({"ok": True, "task_id": "current-task", "status": "dispatched"})},
                          {"role": "user", "content": f'<GroupContext>\nGroupContext.session_id: "{SID}"\n'
                           f'GroupContext.recipient: "{MANAGER}"\n</GroupContext>\n[from:{target}] {raw}'}]

        def retry(action, reference):
            return typed_handoff({"tool": "exec", "action": action, "session_id": SID, "source": reference})

        def received(action, reference):
            self.responses.extend([deal_answer(), retry(action, reference)])
            rc, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
            self.assertEqual(rc, 200)
            frames = [json.loads(line)["message"] for line in wire.splitlines()]
            args = frames[0]["tool_calls"][0]["function"]["arguments"]
            return shlex.split(args["command"]), frames[0]["content"]

        command, text = received("status", "current_callback")
        self.assertEqual(command, ["python3", SCRIPT, "status", "--session", SID])
        self.assertEqual(text, "")
        changed = copy.deepcopy(d)
        changed["messages"][-1]["content"] = changed["messages"][-1]["content"].replace(target, "另一席")
        self.forward(changed)
        stale = result(copy.deepcopy(d), ["status", "--session", SID], {**status, "round": "3/6"})
        self.forward(stale)
        result(d, ["status", "--session", SID], status)
        command, text = received("mask", "current_callback")
        self.assertEqual(command, ["python3", SCRIPT, "mask", "--session", SID, "--seat", "3", "--text=" + raw])
        self.assertEqual(text, "")
        result(d, command[2:], {"seat": 3, "label": "3号", "text": "经裁判遮蔽的公开文字"})
        command, text = received("open-round", "current_mask")
        self.assertEqual(command, ["python3", SCRIPT, "open-round", "--session", SID])
        self.assertEqual(text, "3号的遗言：「经裁判遮蔽的公开文字」")
        self.responses.extend([deal_answer(), retry("open-round", "current_callback")])
        rc, _, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(rc, 422)

    def test_visible_eulogy_uses_original_task_message_and_target(self):
        def echo(phase, pending, host=MANAGER):
            return result(native_turn(MANAGER, "开票结束。"), ["status", "--session", SID],
                          {"phase": phase, "pending_ping": pending, "referee_uuid": host})
        active = echo("AWAIT_NEXT_ROUND", "出局玩家")
        def answer(command):
            entry = {"function": {"name": "exec", "arguments": {"command": command}}}
            frame = {"message": {"role": "assistant", "content": "", "tool_calls": [entry]},
                     "done": True, "done_reason": "stop"}
            return json.dumps(frame).encode() + b"\n"

        cmd = shlex.join(["python3", SCRIPT, "render-ping", "--session", SID])
        wrong = answer(cmd + " --target_bot another-seat")
        self.responses.extend([wrong, typed_command("render-ping")])
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(active).encode())
        self.assertEqual(status, 200)
        self.assertTrue(matches_native_call(wire, True, ExpectedCall(SID, "render-ping")))
        self.assertEqual(len(self.seen), 2)
        self.assertIn("render-ping", self.seen[0][1]["messages"][-1]["content"])
        self.assertNotIn("tools", self.seen[-1][1])
        self.assertNotIn("Earlier private hand", str(self.seen[-1][1]))
        self.assertNotIn("eulogy_handoff", active["messages"][-1]["content"])
        ready = echo("AWAIT_NEXT_ROUND", None)
        open_next = answer(shlex.join(["python3", SCRIPT, "open-round", "--session", SID]))
        self.responses.append(open_next)
        sent = self.forward(ready, open_next)
        self.assertNotIn("eulogy_handoff", json.loads(sent[-1]["content"]))
        for data in (echo("VOTE_RUNNING", "出局玩家"), echo("AWAIT_NEXT_ROUND", "出局玩家", HUMAN)):
            sent = self.forward(data)
            self.assertNotIn("eulogy_handoff", json.loads(sent[-1]["content"]))

    def test_invalid_eulogy_lookup_cannot_skip_the_task_or_run_in_another_room(self):
        scope = ExpectedCall(SID, "render-ping")
        for suffix in ("--session another_room", f"--session {SID} --target_bot name",
                       f"--session {SID} && echo second"):
            d = result(native_turn(MANAGER, "计票完成。"), ["status", "--session", SID],
                       {"phase": "AWAIT_NEXT_ROUND", "pending_ping": "出局玩家", "referee_uuid": MANAGER})
            entry = {"function": {"name": "exec", "arguments": {"command": f"python3 {SCRIPT} render-ping {suffix}"}}}
            frame = {"message": {"role": "assistant", "content": "", "tool_calls": [entry]},
                     "done": True, "done_reason": "stop"}
            wire = json.dumps(frame).encode()
            self.assertFalse(matches_native_call(wire, True, scope))
            self.responses.extend([wire, wire])
            status, _, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
            self.assertEqual(status, 422)

    def test_rendered_eulogy_requires_the_original_recipient_and_message(self):
        target, message = "出局 Bot", "请说本轮遗言，保留这一整条任务。"
        d = native_turn(MANAGER, "开票结束。")
        result(d, ["render-ping", "--session", SID], {"kind": "eulogy", "target_bot": target, "message": message})
        d["tools"].append({"type": "function", "function": {"name": "bcs_assign_task", "parameters": {}}})
        def assignment(name, body, other=False):
            args = {"target_bot": name, "message": body}
            if other:
                args["seat"] = 1
            fn = {"name": "bcs_assign_task", "arguments": args}
            return json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": [{"function": fn}]},
                               "done": True, "done_reason": "stop"}).encode()
        good = assignment(target, message)
        self.responses.append(good)
        self.forward(d, good)
        ref = {"tool": "bcs_assign_task", "target_bot": target, "message_from": "render-ping.message"}
        self.responses.extend([assignment(target, "改写的遗言要求"), typed_handoff(ref)])
        status, wire, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        scope = ExpectedCall(SID, "dispatch-eulogy", assignment={"target_bot": target, "message": message})
        self.assertEqual(status, 200)
        self.assertTrue(matches_native_call(wire, True, scope))
        self.assertNotIn("tools", self.seen[-1][1])
        self.assertNotIn("Earlier private hand", str(self.seen[-1][1]))
        for changed in ({"target_bot": "另一席"}, {"message_from": "earlier.message"},
                        {"message": message}, {"tool": "exec"}):
            self.responses.extend([assignment(target, message, other=True), typed_handoff({**ref, **changed})])
            status, _, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
            self.assertEqual(status, 422)
        unscoped = copy.deepcopy(d)
        unscoped["messages"][-1]["content"] = json.dumps({"ok": True, "session": SID, "kind": "standby",
                                                        "target_bot": target, "message": message})
        self.forward(unscoped)

    def test_successful_original_eulogy_dispatch_ends_activation_without_reassigning(self):
        d = native_turn(MANAGER, "本轮已开票。")
        target, message = "出局 Bot", "原裁判生成的遗言任务"
        result(d, ["render-ping", "--session", SID], {"kind": "eulogy", "seat": 4, "target_bot": target, "message": message})
        d["tools"].append({"type": "function", "function": {"name": "bcs_assign_task", "parameters": {}}})
        assignment = {"name": "bcs_assign_task", "arguments": {"target_bot": target, "message": message}}
        d["messages"] += [{"role": "assistant", "content": "", "tool_calls": [{"function": assignment}]},
                          {"role": "tool", "tool_name": "bcs_assign_task",
                           "content": json.dumps({"ok": True, "status": "dispatched", "task_id": "local-task"})}]
        def typed_wait(text):
            return json.dumps({"message": {"role": "assistant", "content": json.dumps({"acknowledgement": text})},
                               "done": True, "done_reason": "stop"}).encode()
        scope = ExpectedCall(SID, "await-eulogy")
        self.assertFalse(repaired_native_frame(typed_wait("重复派发"), False, scope))
        self.responses.extend([deal_answer(), typed_wait("NO_REPLY")])
        status, raw, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 200)
        self.assertTrue(matches_native_call(raw, True, scope))
        self.assertEqual(len(self.seen), 2)
        self.assertNotIn("tools", self.seen[-1][1])
        self.assertEqual(self.seen[-1][1]["messages"][-1]["content"], d["messages"][-1]["content"])
        self.assertNotIn("Earlier private hand", str(self.seen[-1][1]["messages"]))
        self.assertIn("NO_REPLY", str(self.seen[-1][1]["messages"]))
        d["messages"][-2]["tool_calls"][0]["function"]["arguments"]["target_bot"] = "另一席"
        self.forward(d)
        self.assertEqual(len(self.seen), 3)

    def test_native_node_retries_prior_to_delivery_and_preserves_accepted_response_bytes(self):
        d = native_turn("bcs_state_machine", node_text("tally"))
        d["stream"] = False
        wrong = node_answer("tally", {"2": "父节点原话", "5": "我投2号"}, stream=False)
        good = node_answer("tally", stream=False)
        self.responses.extend([wrong, typed_answer("tally")])
        status, raw, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 200)
        self.assertEqual(len(self.seen), 2)
        self.assertEqual(self.seen[1][1]["format"]["properties"]["argv"]["maxItems"], 12)
        self.assertNotIn("tools", self.seen[1][1])
        scope = ExpectedCall(SID, "votes-set", tuple(submission(node_text("tally"), "tally")[1]))
        self.assertTrue(matches_native_call(raw, False, scope))
        expected_cmd = shlex.split(json.loads(good)["message"]["tool_calls"][0]["function"]["arguments"]["command"])
        actual_cmd = shlex.split(json.loads(raw)["message"]["tool_calls"][0]["function"]["arguments"]["command"])
        self.assertEqual(actual_cmd[:-1], expected_cmd[:-1])
        self.assertEqual(json.loads(actual_cmd[-1]), json.loads(expected_cmd[-1]))

    def test_native_node_returns_error_if_model_twice_omits_or_changes_submission(self):
        d = native_turn("bcs_state_machine", node_text("collect"))
        self.responses.extend([self.stream, typed_answer("collect", seat_five="改写")])
        status, raw, _ = request(self.port, "/referee-native/api/chat", json.dumps(d).encode())
        self.assertEqual(status, 422)
        self.assertEqual(len(self.seen), 2)
        self.assertNotIn("tool_calls", raw.decode())
        self.assertNotIn("改写", raw.decode())

    def test_streamed_repair_keeps_model_authored_values_and_rejects_another_round(self):
        action, flags = submission(node_text("collect"), "collect")
        scope = ExpectedCall(SID, action, tuple(flags))
        answer = typed_answer("collect")
        raw = repaired_native_frame(answer, True, scope)
        parts = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual([part["done"] for part in parts], [False, True])
        self.assertTrue(matches_native_call(raw, True, scope))
        bad = json.loads(answer)
        plan = json.loads(bad["message"]["content"])
        plan["argv"][6] = "4"
        bad["message"]["content"] = json.dumps(plan)
        self.assertIsNone(repaired_native_frame(json.dumps(bad).encode(), True, scope))

    def test_only_a_complete_native_frame_with_a_literal_original_artifact_is_accepted(self):
        parent = "原话含'引号'和$符号"
        raw = node_answer("collect", {"2": parent, "5": '{"vote":"我投2号"}'}, stream=False)
        action, flags = submission(node_text("collect").replace("父节点原话", parent), "collect")
        scope = ExpectedCall(SID, action, tuple(flags))
        self.assertTrue(matches_native_call(raw, False, scope))
        obj = json.loads(raw)
        args = obj["message"]["tool_calls"][0]["function"]["arguments"]
        args["command"] = args["command"].replace("--json ", "--json  ", 1) + " extra"
        self.assertFalse(matches_native_call(json.dumps(obj).encode(), False, scope))
        obj = json.loads(raw)
        obj["done"] = False
        self.assertFalse(matches_native_call(json.dumps(obj).encode(), False, scope))
        obj["done"] = True
        obj["error"] = "provider failed"
        self.assertFalse(matches_native_call(json.dumps(obj).encode(), False, scope))

    def test_model_discovery_proxies_only_read_operations(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            c.request("GET", "/referee-native/api/tags")
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, b'{"models":[]}'))
        finally:
            c.close()
        self.assertEqual(self.seen, [("/api/tags", None)])
        status, _, _ = request(self.port, "/referee-native/api/show", b'{"model":"local"}')
        self.assertEqual(status, 200)
        self.assertEqual(self.seen[-1], ("/api/show", {"model": "local"}))
        status, _, _ = request(self.port, "/referee-native/api/create")
        self.assertEqual(status, 404)
        self.assertEqual(len(self.seen), 2)
