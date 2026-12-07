"""Validate native actions and resolve bounded model-authored repairs."""
from dataclasses import dataclass
import json
import re
import shlex

from referee_turn import SCRIPT, Move


@dataclass(frozen=True)
class ExpectedCall:
    session: str
    action: str
    flags: tuple[str, ...] = ()
    human_seat: int = 0
    human_word: str = ""
    source: str = ""
    assignment: dict | None = None
    announcement: str = ""
    verified_move: Move | None = None


def matches_native_call(raw, streamed, required):
    """Check a model-authored deal or node submission before delivery to OpenClaw."""
    try:
        chunks = [json.loads(line) for line in raw.splitlines() if line.strip()] if streamed else [json.loads(raw)]
        if (not chunks or chunks[-1].get("done") is not True or chunks[-1].get("done_reason") not in (None, "stop")
                or any(chunk.get("error") for chunk in chunks) or any(chunk.get("done") for chunk in chunks[:-1])):
            return False
        messages = [chunk["message"] for chunk in chunks]
        if any(m.get("role") != "assistant" for m in messages):
            return False
        calls = [call for message in messages for call in message.get("tool_calls", [])]
        if required.action == "await-eulogy":
            return not calls and "".join(m.get("content", "") for m in messages).strip() == "NO_REPLY"
        if len(calls) != 1:
            return False
        fn = calls[0]["function"]
        if required.verified_move is not None:
            move = required.verified_move
            before = next(i for i, message in enumerate(messages) if message.get("tool_calls"))
            visible = "".join(m.get("content", "") for m in messages)
            return (fn.get("name") == "exec" and fn.get("arguments") == {"command": move.command}
                    and visible.strip() == move.text
                    and "".join(m.get("content", "") for m in messages[:before+1]).strip() == move.text)
        if required.assignment is not None:
            return (fn.get("name") == "bcs_assign_task" and fn.get("arguments") == required.assignment
                    and not any(m.get("content", "").strip() for m in messages))
        if fn["name"] != "exec" or set(fn["arguments"]) != {"command"}:
            return False
        command = fn["arguments"]["command"].strip()
        argv = shlex.split(command)
        if (argv[:1] == ["cd"] and len(argv) > 3 and argv[2] == "&&" and argv[1].startswith("/")
                and argv[1].endswith("/workspaces/undercover-referee")):
            argv = argv[3:]
            command = command.replace(" && ", " ", 1)
        if required.human_seat or required.announcement:
            call_frame = next(i for i, message in enumerate(messages) if message.get("tool_calls"))
            before_call = "".join(m.get("content", "") for m in messages[:call_frame + 1])
            if required.announcement:
                valid_text = before_call.strip() == required.announcement
            else:
                seat = str(required.human_seat)
                valid_text = required.human_word in before_call and re.search(
                    rf"(?<!\d){seat}\s*号|座位[是为：:\s]*{seat}(?!\d)", before_call)
            return bool(valid_text and re.fullmatch(r"""[\w ./:,'"\t-]+""", command)
                        and argv == ["python3", SCRIPT, required.action, "--session", required.session])
        if any(m.get("content", "").strip() for m in messages):
            return False
        if required.action in ("render-ping", "reveal"):
            return bool(re.fullmatch(r"""[\w ./:,'"\t-]+""", command)
                        and argv == ["python3", SCRIPT, required.action, "--session", required.session])
        flags = required.flags
        if len(argv) != 13 or argv[:3] != ["python3", SCRIPT, required.action] or argv[-2] != "--json":
            return False
        # The shell must receive one literal JSON argument, including when an artifact
        # contains quotes or shell punctuation. Keep the executable prefix literal too.
        literal = shlex.quote(argv[-1])
        if not command.endswith("--json " + literal):
            return False
        prefix = command[:-len(literal)]
        if not re.fullmatch(r"""[\w ./:,'"%=@+\t-]+""", prefix):
            return False
        options = dict(zip(argv[3:-2:2], argv[4:-2:2]))
        expected = {"--session": required.session, **dict(zip(flags[:-2:2], flags[1:-2:2]))}
        return options == expected and json.loads(argv[-1]) == json.loads(flags[-1])
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return False


def repair_request(data, required):
    """Ask the same model to write the checked payload in a simpler representation."""
    if required.verified_move is not None:
        fields = ("tool", "action", "session_id", "source")
        schema = {"type": "object", "properties": {k: {"type": "string"} for k in fields},
                  "required": list(fields), "additionalProperties": False}
        guide = ("选择工具 exec、本次动作、会话和已核对的来源。current_delivery 是本次主持投递，current_status 是本次裁判状态。"
                 "source 选 current_callback 表示本次回传原话，current_mask 表示原裁判刚返回的遮蔽稿。")
        if required.source == "lobby_roster":
            guide = "选择 exec、开局动作和会话。lobby_roster 表示原裁判刚核验的本局开局名单。"
        source = json.dumps({"session_id": required.session, "action": required.action, "source": required.source})
    elif required.action == "await-eulogy":
        schema = {"type": "object", "properties": {"acknowledgement": {"type": "string"}},
                  "required": ["acknowledgement"], "additionalProperties": False}
        guide = ("任务已成功派发。按照 OpenClaw 协议填写本次等待回执应返回的静默文本 NO_REPLY，"
                 "将它写入 acknowledgement。")
        source = data["messages"][-1]["content"]
    elif required.assignment is not None:
        fields = {k: {"type": "string"} for k in ("tool", "target_bot", "message_from")}
        schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
        guide = ("当前原裁判已返回遗言任务。选择用于派发的工具和回执中的目标。"
                 "若要原样转发本次任务，请在 message_from 填写 render-ping.message。")
        source = data["messages"][-1]["content"]
    elif required.action in ("render-ping", "reveal", "finish"):
        fields = ("tool", "program", "script", "subcommand", "session_flag", "session_id")
        schema = {"type": "object", "properties": {k: {"type": "string"} for k in fields},
                  "required": list(fields), "additionalProperties": False}
        guide = ("为本次原裁判回执填写一个原生工具调用。tool 是 exec，program 是 python3，"
                 "script 是 skills/undercover-game-referee/scripts/undercover.py，subcommand 是 "
                 + required.action + "，session_flag 是 --session，session_id 逐字复制本次回执的 session。")
        if required.announcement:
            schema["properties"]["announcement_from"] = {"type": "string"}
            schema["required"].append("announcement_from")
            guide += "若要在关闭前公布本次 reveal 的完整终局稿，在 announcement_from 填写 current_reveal。"
        source = data["messages"][-1]["content"]
    else:
        seats = list(json.loads(required.flags[-1]))
        schema = {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "argv": {"type": "array", "items": {"type": "string"}, "minItems": 12, "maxItems": 12},
                "parents": {"type": "object", "properties": {s: {"type": "string"} for s in seats},
                            "required": seats, "additionalProperties": False},
            },
            "required": ["tool", "argv", "parents"], "additionalProperties": False,
        }
        guide = ("为当前状态机节点产生一个真实的原生工具调用，把工具名填入 tool 字段。argv 恰好是 12 个字符串，"
                 "最后一项是 --json。parents 单独存放 JSON 参数，逐席写出收到的原文。传输层只负责 JSON 和 shell 转义。"
                 "人类的 JSON 票也是一整段字符串。 命令使用 python3 skills/undercover-game-referee/scripts/undercover.py 开头。"
                 "会话和所有参数从本次真实投递读取。只交 JSON。")
        if required.action == "votes-set":
            guide += ("parents 逐项复制最后给出的父产物映射。普通票的值保持原来的短句，例如“我投3号”。"
                      "不要另加 seat 或 vote 字段。若原值本身就是 JSON 文本，保留完整字符串，包括其空格。")
        source = required.source + "\n当前会话 " + required.session + "。本节点的父产物映射 " + required.flags[-1]
    return {"model": data.get("model"), "stream": False, "think": False, "format": schema,
            "options": data.get("options", {}),
            "messages": [{"role": "system", "content": guide}, {"role": "user", "content": source}]}


def repaired_native_frame(raw, streamed, required):
    """Serialize the model’s argument values or resolve its validated receipt reference."""
    try:
        frame = json.loads(raw)
        if (frame.get("done") is not True or frame.get("done_reason") != "stop" or frame.get("error")
                or frame["message"].get("role") != "assistant" or frame["message"].get("tool_calls")):
            return
        plan = json.loads(frame["message"]["content"])
        if required.verified_move is not None:
            if plan != {"tool": "exec", "action": required.action, "session_id": required.session, "source": required.source}:
                return
            move = required.verified_move
            call = {"function": {"name": plan["tool"], "arguments": {"command": move.command}}}
            message = {"role": "assistant", "content": move.text, "tool_calls": [call]}
        elif required.action == "await-eulogy":
            if set(plan) != {"acknowledgement"} or not isinstance(plan["acknowledgement"], str):
                return
            message = {"role": "assistant", "content": plan["acknowledgement"]}
        elif required.assignment is not None:
            if set(plan) != {"tool", "target_bot", "message_from"} or plan["message_from"] != "render-ping.message":
                return
            # Resolve only the current validated judge receipt. The model chooses the
            # tool, recipient and reference. It cannot replace or abbreviate the task.
            args = {"target_bot": plan["target_bot"], "message": required.assignment["message"]}
            call = {"function": {"name": plan["tool"], "arguments": args}}
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        elif required.action in ("render-ping", "reveal", "finish"):
            command_fields = ("program", "script", "subcommand", "session_flag", "session_id")
            fields = {"tool", *command_fields}
            if required.announcement:
                fields.add("announcement_from")
                if plan.get("announcement_from") != "current_reveal":
                    return
            if set(plan) != fields or not all(isinstance(plan[k], str) for k in command_fields):
                return
            args = [plan[k] for k in command_fields]
            call = {"function": {"name": plan["tool"], "arguments": {"command": shlex.join(args)}}}
            message = {"role": "assistant", "content": required.announcement, "tool_calls": [call]}
        else:
            args = plan["argv"]
            if (set(plan) != {"tool", "argv", "parents"} or not isinstance(args, list) or len(args) != 12
                    or not all(isinstance(arg, str) for arg in args) or not isinstance(plan["parents"], dict)):
                return
            # Even the executable, flags, seat IDs and original strings come from the reply.
            command = shlex.join([*args, json.dumps(plan["parents"], ensure_ascii=False)])
            call = {"function": {"name": plan["tool"], "arguments": {"command": command}}}
            message = {"role": "assistant", "content": "", "tool_calls": [call]}
        if streamed:
            meta = {key: frame[key] for key in ("model", "created_at") if key in frame}
            first = {**meta, "message": message, "done": False}
            last = {**frame, "message": {"role": "assistant", "content": ""}}
            candidate = b"".join(json.dumps(part, ensure_ascii=False).encode() + b"\n" for part in (first, last))
        else:
            candidate = json.dumps({**frame, "message": message}, ensure_ascii=False).encode()
        if matches_native_call(candidate, streamed, required):
            return candidate
    except (AttributeError, KeyError, ValueError, TypeError):
        return
