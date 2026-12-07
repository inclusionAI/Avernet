"""Prepare verified inputs for a native Ollama manager and identify calls to validate."""
import json
import shlex

from native_calls import ExpectedCall, matches_native_call
from referee_nodes import submission
from referee_turn import SCRIPT, after_receipt, command, delivery, eulogy_return, finale_announcement, init_arguments, offered_tools, verified_command, winning_tally


DEAL_GUIDE = (
    "这一轮要交付真人手牌并派发首轮。单发文字会结束本次激活。"
    "在同一条 assistant 回复的 content 写真人座位和词，并在 tool_calls 中调用原版工具。"
    "以原始工具回执为准。"
)


ECHO_GUIDE = "你在本次会话收到自己刚播报的公开产物。回灌是新的主持激活，先用 exec 调用原裁判 status 查本次会话，再按真实阶段继续。"


def node_example(node):
    """Use a different room and seats. The current room's command is never prewritten."""
    if node == "collect":
        verb, action, parents = "speak", "speeches-set", {"1": "平时能反复看。", "2": "放桌上随手拿。"}
    else:
        verb, action, parents = "vote", "votes-set", {"1": "我投2号", "2": '{"vote":"我投1号"}'}
    sample_session = "bcs_grp_example:a1b2c3d4"
    cmd = shlex.join([
        "python3", SCRIPT, action, "--session", sample_session, "--round", "2", "--stage", "pk",
        "--attempt", "1", "--json", json.dumps(parents, ensure_ascii=False, separators=(",", ":")),
    ])
    upstream = "\n\n".join(f"[{verb}_{seat}]\n{text}" for seat, text in parents.items())
    arguments = json.dumps({"command": cmd}, ensure_ascii=False)
    return (f"[State Machine Task]\nnode_id: {node}\n[Input]\n" '{"round":2}'
            f"\n\n[Upstream Outputs]\n{upstream}\n\n[Instruction]\n"
            f"将原话交给裁判，用 {action} --session <本次会话> --round 2 --stage pk --attempt 1 --json <JSON>。"
            f"会话为 {sample_session}。\n该回合主持使用 exec 工具，工具参数为 {arguments}。")


def native_exchange(call, result, name):
    calls = call.get("tool_calls")
    if (call.get("role") != "assistant" or result.get("role") != "tool" or result.get("tool_name") != name
            or not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict)):
        return
    entry = calls[0]
    # OpenClaw can send a call ID and only a tool name on the adjacent native result.
    if result.get("tool_call_id") is not None and entry.get("id") != result["tool_call_id"]:
        return
    fn = entry.get("function")
    if not isinstance(fn, dict) or fn.get("name") != name or not isinstance(fn.get("arguments"), dict):
        return
    try:
        payload = json.loads(result["content"])
    except (KeyError, TypeError, ValueError):
        return
    if isinstance(payload, dict) and payload.get("ok") is True:
        return fn["arguments"], payload


def native_receipt(call, result, session):
    exchange = native_exchange(call, result, "exec")
    if exchange:
        return verified_command(exchange[0].get("command"), exchange[1], session)


def rendered_eulogy(call, result, session):
    receipt = native_receipt(call, result, session)
    if not receipt or receipt[0] != ["render-ping", "--session", session]:
        return
    ping = receipt[1]
    if (ping.get("kind") == "eulogy" and isinstance(ping.get("message"), str) and ping["message"]
            and isinstance(ping.get("target_bot"), str) and ping["target_bot"]):
        return {"target_bot": ping["target_bot"], "message": ping["message"]}


def dispatched_eulogy(current, session):
    if len(current) < 5:
        return False
    expected = rendered_eulogy(current[-4], current[-3], session)
    assigned = native_exchange(current[-2], current[-1], "bcs_assign_task")
    if not expected or not assigned:
        return False
    args, receipt = assigned
    return (args == expected and receipt.get("status") == "dispatched"
            and isinstance(receipt.get("task_id"), str) and bool(receipt["task_id"]))


def clarify_eulogy(current, origin):
    if len(current) < 3:
        return
    receipt = native_receipt(current[-2], current[-1], origin.session)
    if not receipt or receipt[0] != ["status", "--session", origin.session]:
        return
    state = receipt[1]
    if (state.get("referee_uuid") == origin.recipient and state.get("phase") == "AWAIT_NEXT_ROUND"
            and isinstance(state.get("pending_ping"), str) and state["pending_ping"]):
        state["eulogy_handoff"] = ("本次开票稿回灌收到的 pending_ping 是显示名。先用 exec 执行原裁判 render-ping --session <本局会话>，只传这一个选项。"
                                  "目标是命令的输出，不传 --target_bot。取回 target_bot 和完整 message 后再按回执派发。")
        current[-1] = {**current[-1], "content": json.dumps(state, ensure_ascii=False)}
        return ExpectedCall(origin.session, "render-ping")


def terminal_action(current, origin, task):
    if origin.node != "tally" or len(current) < 3:
        return
    receipt = native_receipt(current[-2], current[-1], origin.session)
    if not receipt:
        return
    revealed = receipt[0] == ["reveal", "--session", origin.session]
    end = len(current) - 2 if revealed else len(current)
    if end < 3:
        return
    call, result = current[end-2:end]
    tally = native_receipt(call, result, origin.session)
    if not winning_tally(tally):
        return
    # Bind the winning receipt to this task's round, stage, attempt and exact parent votes.
    frame = json.dumps({"message": call, "done": True}).encode()
    if not matches_native_call(frame, False, ExpectedCall(origin.session, task[0], tuple(task[1]))):
        return
    if not revealed:
        return ExpectedCall(origin.session, "reveal")
    winner = tally[1].get("winner")
    headers = {"civilian": "游戏结束！\n平民胜利！", "undercover": "游戏结束！\n卧底胜利！"}
    if winner not in headers or receipt[1].get("winner") != winner or receipt[1].get("finale_header") != headers[winner]:
        return
    public = finale_announcement(tally[1], receipt[1])
    if public:
        return ExpectedCall(origin.session, "finish", announcement=public)


def invited_start(messages, index, origin):
    """Bind a human start to the original begin receipt immediately before the invitation."""
    if index < 3:
        return
    call, result, invitation = messages[index - 3:index]
    text = invitation.get("content")
    if (invitation.get("role") != "assistant" or invitation.get("tool_calls")
            or not isinstance(text, str) or "开始" not in text):
        return
    receipt = native_receipt(call, result, origin.session)
    if not receipt:
        return
    args, roster = receipt
    if (args[0] == "begin" and len(args) == 5 and dict(zip(args[1::2], args[2::2])) ==
            {"--session": origin.session, "--referee-uuid": origin.recipient}):
        move = after_receipt(origin, args, roster)
        if move and move.name == "init":
            return move


def echo_stage(current, origin):
    if len(current) == 1:
        move = command("status", origin.session)
        return ExpectedCall(origin.session, "status", source="current_delivery", verified_move=move)
    if len(current) >= 3:
        checked = native_receipt(current[-2], current[-1], origin.session)
        if checked and checked[0] == ["status", "--session", origin.session]:
            move = after_receipt(origin, *checked)
            if move and move.name in ("open-round", "open-vote"):
                return ExpectedCall(origin.session, move.name, source="current_status", verified_move=move)


def callback_exchange(call, result):
    name = result.get("tool_name")
    if name not in ("exec", "bcs_assign_task"):
        return
    pair = native_exchange(call, result, name)
    if pair and (name != "bcs_assign_task" or pair[1].get("status") == "dispatched"):
        return name, *pair


def prepare_callback(data, messages, index):
    user = messages[index]
    if "</GroupContext>" not in user["content"]:
        return
    move = eulogy_return(messages, index, exchange=callback_exchange, read_receipt=native_receipt)
    if not move or move.name not in ("status", "mask", "open-round"):
        return
    args = shlex.split(move.command)
    sid = args[args.index("--session") + 1]
    source = "current_mask" if move.name == "open-round" else "current_callback"
    guides = {"status": "这位出局玩家已按本次遗言任务返回。请先用原裁判 status 核对本局当前轮次。",
              "mask": "当前轮次和出局玩家已核对。请用原裁判 mask 检查此次回传的整句原话。",
              "open-round": "原裁判已检查此次遗言。同一回复先公布经遮蔽的文字，再用原裁判 open-round 开下一轮。"}
    note = guides[move.name] + ("\n本次经核对的公开稿：" + move.text if move.text else "")
    instructions = [m for m in messages[:index] if m.get("role") in ("system", "developer")]
    data["messages"] = instructions + [{**user, "content": user["content"] + "\n\n" + note}, *messages[index+1:]]
    return "eulogy-return-" + move.name, ExpectedCall(sid, move.name, source=source, verified_move=move)


def prepare_native(data):
    """Return the matched activation and the expected native call, when it needs validation."""
    messages = data.get("messages")
    if ("exec" not in offered_tools(data) or not isinstance(messages, list)
            or not all(isinstance(message, dict) for message in messages)):
        return
    index = next((i for i in reversed(range(len(messages))) if messages[i].get("role") == "user"), None)
    if index is None:
        return
    user = messages[index]
    if not isinstance(user.get("content"), str):
        return
    origin = delivery(user["content"])
    if not origin:
        return prepare_callback(data, messages, index)
    if origin.node or origin.sender == origin.recipient:
        # BCN supplies the current activation. OpenClaw also sends the prior private
        # conversation. Preserve the system instructions and this activation's receipts.
        instructions = [m for m in messages[:index] if m.get("role") in ("system", "developer")]
        current = messages[index:]
        if not origin.node:
            if dispatched_eulogy(current, origin.session):
                guide = "原裁判的遗言任务已经成功派发。本次激活到此结束，只回复 NO_REPLY。等新的任务回执再继续主持。"
                current[0] = {**user, "content": user["content"] + "\n\n" + guide}
                data["messages"] = instructions + current
                return "eulogy-dispatched", ExpectedCall(origin.session, "await-eulogy")
            if len(current) >= 3 and "bcs_assign_task" in offered_tools(data):
                assignment = rendered_eulogy(current[-2], current[-1], origin.session)
                if assignment:
                    guide = "原裁判已给出遗言任务。现在调用 bcs_assign_task，原样传入回执中的 target_bot 和完整 message。"
                    current[0] = {**user, "content": user["content"] + "\n\n" + guide}
                    data["messages"] = instructions + current
                    return "eulogy-task", ExpectedCall(origin.session, "dispatch-eulogy", assignment=assignment)
            current[0] = {**user, "content": user["content"] + "\n\n" + ECHO_GUIDE}
            expected = clarify_eulogy(current, origin)
            data["messages"] = instructions + current
            if expected:
                return "eulogy-render", expected
            return "self-echo", echo_stage(current, origin)
        task = submission(origin.body, origin.node)
        if not task:
            return
        if len(current) == 1:
            example = node_example(origin.node)
            current[0] = {**user, "content": user["content"] +
                          "\n\n工具操作格式示例，仅演示另一局的数据。\n" + example +
                          "\n\n继续本次真实投递。\n本节点的直接父产物按席位为 " + task[1][-1] +
                          "\n请先实际执行本次节点要求的裁判工具，等工具返回再作答。"}
        expected = terminal_action(current, origin, task)
        if expected:
            guide = ("本节点刚由原裁判计票判胜。请在当前 tally 内执行原裁判 reveal，只传本局 --session。"
                     if expected.action == "reveal" else
                     "本局原裁判已揭晓。请在同一条回复中先发完整终局稿，再用 exec 调用 finish，只传本局 --session。"
                     + "\n" + expected.announcement)
            current[0] = {**user, "content": user["content"] + "\n\n" + guide}
            data["messages"] = instructions + current
            return "winning-tally-" + expected.action, expected
        data["messages"] = instructions + current
        if len(current) == 1:
            return origin.node + "-inputs", ExpectedCall(origin.session, task[0], tuple(task[1]), source=user["content"])
        return origin.node + "-receipt", None

    if not origin.start:
        return
    if len(messages) == index + 1:
        move = invited_start(messages, index, origin)
        if move:
            guide = "刚才收到开局邀请的真人已回复开始。请用 exec 按原裁判 begin 回执中的 init_command 建立本局。"
            messages[index] = {**user, "content": user["content"] + "\n\n" + guide}
            return "invited-start", ExpectedCall(origin.session, "init", source="lobby_roster", verified_move=move)
    if len(messages) < index + 3:
        return
    matched = native_receipt(messages[-2], messages[-1], origin.session)
    if not matched:
        return
    args, result = matched
    if result.get("referee_uuid") != origin.recipient:
        return
    if (args[0] == "begin" and len(args) == 5 and dict(zip(args[1::2], args[2::2])) ==
            {"--session": origin.session, "--referee-uuid": origin.recipient}):
        guidance = result.get("next_action")
        if (result.get("human_present") is True and result.get("human_actor_id") == origin.sender
                and init_arguments(origin, result) and isinstance(guidance, str)
                and "开始" in guidance and "不 init" in guidance):
            # The original lobby guidance predates this authenticated human start.
            del result["next_action"]
            result["current_activation"] = {
                "source": "human_start", "verified_human": True,
                "instruction": "真人已回复开始。现在请用 exec 执行本回执 init_command 的完整参数。"
                               "uc 指 python3 skills/undercover-game-referee/scripts/undercover.py。",
            }
            messages[-1] = {**messages[-1], "content": json.dumps(result, ensure_ascii=False)}
            return "begin-verified", None
    if (args[0] == "init" and args.count("--human") == 1 and args[args.index("--human") + 1:][:1] == [origin.sender]
            and result.get("phase") == "AWAIT_START" and type(result.get("human_seat")) is int
            and result["human_seat"] > 0 and isinstance(result.get("human_word"), str) and result["human_word"].strip()):
        messages[index] = {**user, "content": user["content"] + "\n\n" + DEAL_GUIDE}
        return "deal", ExpectedCall(origin.session, "open-round", human_seat=result["human_seat"],
                                    human_word=result["human_word"])
