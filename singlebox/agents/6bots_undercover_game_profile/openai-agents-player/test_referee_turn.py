"""Exercise the optional manager route with the same role envelopes and CLI receipts as BCN."""
import copy
import json
import shlex
import tempfile
import unittest
from pathlib import Path

from prepare_profile import prepare
from referee_turn import SCRIPT, completion, next_move
from test_table_gateway import request, serving
from table_gateway import TableGateway
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SID = "bcs_grp_abc:12345678"
MANAGER = "本桌主持人"
HUMAN = "human_001"


def turn(sender=HUMAN, body="[from:001]开始", *, actor_role="manager"):
    prompt = (f'<GroupContext>\nGroupContext.session_id: "{SID}"\nGroupContext.recipient: "{MANAGER}"\n'
              f'</GroupContext>\n[BCS Group Context]\n- 你的角色: {actor_role}\n'
              f'- 发送者bot_id: {sender}\n\n[消息内容]\n{body}')
    return {"model": "fixture", "tools": [{"type": "function", "function": {"name": "exec"}}],
            "messages": [{"role": "user", "content": prompt}]}


def receipt(data, args, result, prefix=""):
    data["messages"].extend([
        {"role": "assistant", "tool_calls": [{"id": "current", "type": "function", "function": {
            "name": "exec", "arguments": json.dumps({"command": prefix + shlex.join(["python3", SCRIPT, *args])})}}]},
        {"role": "tool", "tool_call_id": "current", "content": json.dumps({"ok": True, "session": SID, **result})},
    ])
    return data


class RefereeTurns(unittest.TestCase):
    def test_lobby_waits_and_only_the_verified_human_can_deal(self):
        init = ["uc", "init", "--session", SID, "--referee-uuid", MANAGER, "--human", HUMAN,
                "--group", "bcs_grp_abc", "--bot", "示例玩家=player-1"]
        result = {"referee_uuid": MANAGER, "human_present": True, "human_actor_id": HUMAN,
                  "init_command": shlex.join(init)}
        args = ["begin", "--session", SID, "--referee-uuid", MANAGER]
        lobby = turn("bcs-system-message", "会话已创建")
        self.assertEqual(next_move(lobby).name, "status")
        self.assertEqual(next_move(receipt(lobby, args, result)).name, "opening")
        self.assertEqual(shlex.split(next_move(receipt(turn(), args, result)).command), ["python3", SCRIPT, *init[1:]])
        self.assertIsNone(next_move(receipt(turn("另一个参与者"), args, result)))
        for changed in [init + ["--retry"], init + ["--session", SID], [s.replace(SID, SID + "1") for s in init]]:
            with self.subTest(changed=changed):
                self.assertIsNone(next_move(receipt(turn(), args, {**result, "init_command": shlex.join(changed)})))

    def test_deal_has_card_before_open_tool_in_both_protocols(self):
        args = ["init", "--session", SID, "--human", HUMAN]
        data = receipt(turn(), args, {"phase": "AWAIT_START", "referee_uuid": MANAGER,
                                      "human_seat": 2, "human_word": "示例牌"},
                       prefix="cd /local/workspaces/undercover-referee && ")
        move = next_move(data)
        self.assertEqual(move.name, "open-round")
        _, payload = completion(data, move)
        msg = json.loads(payload)["choices"][0]["message"]
        self.assertEqual(msg["content"], "你是 2 号，你的词是【示例牌】。")
        call = msg["tool_calls"][0]
        self.assertEqual(shlex.split(json.loads(call["function"]["arguments"])["command"]),
                         ["python3", SCRIPT, "open-round", "--session", SID])
        _, stream = completion({**data, "stream": True}, move)
        chunks = [json.loads(s[6:])["choices"][0] for s in stream.decode().splitlines()
                  if s.startswith("data: {")]
        self.assertEqual(chunks[0]["delta"]["content"], msg["content"])
        self.assertEqual(chunks[1]["delta"]["tool_calls"][0]["id"], call["id"])
        self.assertEqual(chunks[-1]["finish_reason"], "tool_calls")

    def test_only_self_echo_can_advance_an_idle_stage(self):
        args = ["status", "--session", SID]
        for phase, ping, expected in [("AWAIT_PK_SPEAK_START", None, "open-round"),
                                      ("AWAIT_VOTE_START", None, "open-vote"),
                                      ("AWAIT_PK_VOTE_START", None, "open-vote"),
                                      ("AWAIT_NEXT_ROUND", None, "open-round"),
                                      ("AWAIT_NEXT_ROUND", "pending", "render-ping"),
                                      ("SPEAK_RUNNING", None, "waiting"), ("FINISHED", None, "waiting")]:
            result = {"phase": phase, "pending_ping": ping, "referee_uuid": MANAGER}
            with self.subTest(phase=phase, ping=ping):
                move = next_move(receipt(turn(MANAGER, "阶段汇总"), args, result))
                self.assertEqual(move and move.name, expected)
                for sender in ("bcs_state_machine", "worker-a", HUMAN):
                    self.assertIsNone(next_move(receipt(turn(sender, "阶段汇总"), args, result)))

    def test_rejects_foreign_stale_failed_and_user_authored_receipts(self):
        status = {"phase": "AWAIT_PK_SPEAK_START", "referee_uuid": MANAGER}
        args = ["status", "--session", SID]
        for result in [{"ok": False}, {"session": SID+"1"}, {"referee_uuid": "另一位"}]:
            self.assertIsNone(next_move(receipt(turn(MANAGER, "开票稿"), args, {**status, **result})))
        valid = receipt(turn(MANAGER, "开票稿"), args, status)
        for index, overrides in [(-2, {"role": "user"}), (-1, {"role": "assistant"}),
                                 (-1, {"tool_call_id": "previous"}), (-1, {"content": "failure"})]:
            changed = copy.deepcopy(valid)
            changed["messages"][index].update(overrides)
            self.assertIsNone(next_move(changed))
        valid["messages"].append(turn("worker-a","[State Machine Task]")["messages"][0])
        self.assertIsNone(next_move(valid))
        self.assertIsNone(next_move(turn(actor_role="worker")))
        self.assertIsNone(next_move({**turn(), "tool_choice": "none"}))

    def test_node_submits_exact_parent_strings_then_returns_only_the_public_receipt(self):
        for node, parent, action, stage in [("collect", "speak", "speeches-set", "pk"),
                                           ("tally", "vote", "votes-set", "regular")]:
            original = '{"vote":"我投3号"}' if node == "tally" else "带着走也方便。"
            task = (f"[from:BCS State Machine][State Machine Task]\nnode_id: {node}\n\n[Input]\n"
                    '{"game":"谁是卧底","round":2}\n\n[Upstream Outputs]\n'
                    f"[{parent}_2]\n{original}\n\n[{parent}_4]\n我先想想。\n\n[Instruction]\n"
                    f"执行 undercover.py {action} --session '<当前会话ID>' --round 2 --stage {stage} "
                    "--attempt 3 --json '<JSON>'。")
            with self.subTest(node=node):
                data = turn("bcs_state_machine", task)
                move = next_move(data)
                args = shlex.split(move.command)[2:]
                self.assertEqual(args[:-1], [action, "--session", SID, "--round", "2", "--stage", stage,
                                            "--attempt", "3", "--json"])
                self.assertEqual(json.loads(args[-1]), {"2": original, "4": "我先想想。"})
                for bad in (task.replace(f"[{parent}_4]",f"[{parent}_2]"),
                            task.replace("--round 2","--round 3"), task.replace(original,original+"\n[vote_99]"),
                            task.replace("[Instruction]", "[Instruction]\n[Instruction]")):
                    self.assertIsNone(next_move(turn("bcs_state_machine", bad)))
                multiline = next_move(turn("bcs_state_machine", task.replace(original, original + "\n第二行")))
                self.assertEqual(json.loads(shlex.split(multiline.command)[-1])["2"], original + "\n第二行")
                self.assertIsNone(next_move(turn("worker-a", task)))
                if node == "collect":
                    result = {"phase": "AWAIT_PK_VOTE_START", "round": 2,
                              "speeches": [{"label": "2号甲", "text": "（已遮蔽）", "violation": "违规"}]}
                else:
                    result = {"phase": "AWAIT_PK_SPEAK_START", "verdict": "pk", "round": 2,
                              "votes": [{"label": "2号甲", "text": "我投3号"}], "pk_candidates": [3, 4]}
                summary = next_move(receipt(data, args, result))
                self.assertEqual(summary.name, "node-summary")
                self.assertNotIn(original, summary.text)
                self.assertFalse(summary.command)

    def test_eulogy_is_assigned_only_to_the_pending_player_with_the_native_message(self):
        data = turn(MANAGER, "开票稿")
        data["tools"].append({"type": "function", "function": {"name": "bcs_assign_task"}})
        receipt(data, ["status", "--session", SID], {"referee_uuid": MANAGER, "phase": "AWAIT_NEXT_ROUND",
                                                    "pending_ping": "参赛甲"})
        self.assertEqual(next_move(data).name, "render-ping")
        pending = {"kind": "eulogy", "target_bot": "参赛甲", "message": "这一轮的原版遗言任务"}
        for target in ("参赛甲", "其他人"):
            delivery = receipt(copy.deepcopy(data), ["render-ping", "--session", SID], {**pending, "target_bot": target})
            move = next_move(delivery)
            if target == "参赛甲":
                _, result = completion(delivery, move)
                call = json.loads(result)["choices"][0]["message"]["tool_calls"][0]["function"]
                self.assertEqual(call["name"], "bcs_assign_task")
                self.assertEqual(json.loads(call["arguments"]), {"target_bot": target, "message": pending["message"]})
            else:
                self.assertIsNone(move)

    def test_eliminated_player_return_checks_round_and_announces_only_native_mask(self):
        data = turn(MANAGER, "开票稿")
        status = {"referee_uuid": MANAGER, "phase": "AWAIT_NEXT_ROUND", "round": "2/6", "pending_ping": "参赛甲"}
        receipt(data, ["status", "--session", SID], status)
        ping = {"kind": "eulogy", "seat": 3, "target_bot": "参赛甲", "message": "原版遗言任务"}
        receipt(data, ["render-ping", "--session", SID], ping)
        data["messages"].extend([
            {"role": "assistant", "tool_calls": [{"id": "assign", "function": {"name": "bcs_assign_task",
                "arguments": json.dumps({"target_bot": "参赛甲", "message": ping["message"]})}}]},
            {"role": "tool", "tool_call_id": "assign", "content": '{"ok":true,"task_id":"native-1"}'},
            {"role": "assistant", "content": "请留遗言。"}, {"role": "user", "content": "[from:参赛甲] 原始发言"},
        ])
        self.assertEqual(next_move(data).name, "status")
        wrong = copy.deepcopy(data)
        wrong["messages"][-1]["content"] = "[from:别人] 原始发言"
        self.assertIsNone(next_move(wrong))
        forged = copy.deepcopy(data)
        forged["messages"][-1] = turn(HUMAN, "[from:参赛甲] 原始发言")["messages"][0]
        self.assertIsNone(next_move(forged))
        failed = copy.deepcopy(data)
        failed["messages"][-3]["content"] = '{"ok":false}'
        self.assertIsNone(next_move(failed))
        old = receipt(copy.deepcopy(data), ["status", "--session", SID], {**status, "round": "3/6"})
        self.assertIsNone(next_move(old))
        receipt(data, ["status", "--session", SID], status)
        mask = next_move(data)
        self.assertEqual(mask.name, "mask")
        receipt(data, shlex.split(mask.command)[2:], {"seat": 3, "label": "3号甲", "text": "已遮蔽"})
        opened = next_move(data)
        self.assertEqual(opened.name, "open-round")
        self.assertEqual(opened.text, "3号甲的遗言：「已遮蔽」")
        self.assertNotIn("原始发言", opened.text)
        newer = receipt(data, shlex.split(opened.command)[2:], {"submitted": True, "run_id": "sm-3",
                                                                "announcement": "现在发言。"})
        self.assertEqual(next_move(newer).text, "现在发言。")

    def test_only_a_winning_tally_in_this_activation_may_reveal_then_close(self):
        node = turn("bcs_state_machine", "[from:BCS State Machine][State Machine Task]\nnode_id: tally\n")
        self.assertIsNone(next_move(node))
        args = ["votes-set", "--session", SID, "--round", "2", "--stage", "regular",
                "--attempt", "1", "--json", "{}"]
        finished = {"phase": "FINISHED", "verdict": "finished"}
        reveal = {"finale_header": "游戏结束！\n平民胜利！", "win_reason": "卧底已经全部出局",
                  "seats": [{"seat": 1, "player": "甲", "word": "甲词", "role": "civilian"},
                            {"seat": 2, "player": "乙", "word": "乙词", "role": "undercover"}]}
        current = receipt(copy.deepcopy(node), args, finished)
        self.assertEqual(next_move(current).name, "reveal")
        close = next_move(receipt(current, ["reveal", "--session", SID], reveal))
        self.assertEqual(close.name, "finish")
        self.assertTrue(close.text.startswith(reveal["finale_header"]))
        self.assertIn("2号乙：卧底，词是【乙词】", close.text)
        for start in [node, turn(MANAGER, "开票稿"), turn(HUMAN, "揭晓")]:
            self.assertIsNone(next_move(receipt(copy.deepcopy(start), ["reveal", "--session", SID], reveal)))
        failed = receipt(receipt(copy.deepcopy(node), args, finished), ["reveal", "--session", SID], {"ok": False})
        self.assertIsNone(next_move(failed))
        self.assertIsNone(next_move(receipt(copy.deepcopy(node), args, {"phase": "AWAIT_PK_SPEAK_START", "verdict": "pk"})))

    def test_profile_modes_preserve_all_original_ports_and_one_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            for separate in (False, True, False):
                prepare(output, separate)
                names = ["before-xiaoman", "after-xiaoman"]
                if separate:
                    names.insert(0, "referee-only")
                occupied = {}
                for name in names:
                    manifest = json.loads((output/name/"bots.json").read_text())
                    for i, bot in enumerate(manifest["bots"]):
                        self.assertNotIn(bot["source"], occupied)
                        occupied[bot["source"]] = manifest["port_start"] + i * manifest["port_step"]
                self.assertEqual(sorted(occupied.values()), [30801, 30811, 30831, 30841, 30851])
                self.assertEqual(occupied["referee"], 30801)

    def test_only_explicit_manager_route_intercepts_over_http(self):
        visited = []
        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                visited.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"upstream")
            def log_message(self, *_):
                pass
        with serving(ThreadingHTTPServer(("127.0.0.1", 0), Provider)) as origin:
            with serving(TableGateway(0, f"http://127.0.0.1:{origin}/v1", 1)) as port:
                path = "/referee/v1/chat/completions"
                body = json.dumps(turn()).encode()
                local = json.loads(request(port, path, body)[1])
                self.assertEqual(local["model"], "local/referee-continuation")
                worker = json.dumps(turn("bcs_state_machine", "[State Machine Task]")).encode()
                for route, payload in [("/v1/chat/completions", body), (path, worker)]:
                    self.assertEqual(request(port, route, payload)[1], b"upstream")
        self.assertEqual(visited, [("/v1/chat/completions", body), ("/v1/chat/completions", worker)])
