"""Fixed host turns on the opt-in referee route. Game facts belong to the original CLI."""
from dataclasses import dataclass
import hashlib
import json
import re
import shlex
import time

from referee_nodes import public_summary, submission

SCRIPT = "skills/undercover-game-referee/scripts/undercover.py"
SESSION = re.compile(r"bcs_grp_[A-Za-z0-9_-]+:[A-Za-z0-9_-]+")
OPENING = ("每人只知道自己的词。请依次在副屏发言，再同时投票。"
           "最高票平票时，候选人各补一句，再投一次。卧底全部出局则平民胜，"
           "剩两人或轮数用完仍有卧底则卧底胜。只看自己的节点。五分钟没有进展可回复「卡住了」。准备好请回复「开始」。")


@dataclass(frozen=True)
class Delivery:
    session: str
    recipient: str
    sender: str
    start: bool
    node: str
    body: str


@dataclass(frozen=True)
class Move:
    name: str
    command: str = ""
    text: str = ""
    assignment: dict | None = None


def message_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p["text"] for p in content if isinstance(p, dict)
                         and p.get("type") == "text" and isinstance(p.get("text"), str))
    return ""


def header_value(header, name):
    values = re.findall(r"(?m)^" + re.escape(name) + r"[ \t]*[:：][ \t]*([^\r\n]+)$", header)
    return values[0].strip() if len(values) == 1 else ""


def delivery(content):
    header, marker, body = message_text(content).partition("[消息内容]")
    verified, end, routing = header.partition("</GroupContext>")
    if not marker or not end or "[BCS Group Context]" not in routing:
        return
    try:
        session = json.loads(header_value(verified, "GroupContext.session_id"))
        recipient = json.loads(header_value(verified, "GroupContext.recipient"))
    except (TypeError, ValueError):
        return
    sender = header_value(routing, "- 发送者bot_id")
    if (not isinstance(session, str) or not SESSION.fullmatch(session) or not isinstance(recipient, str)
            or not recipient or not sender or header_value(routing, "- 你的角色") != "manager"):
        return
    # The transport prepends [from:display name] to human chat. Match the whole start request.
    start = bool(re.fullmatch(r"(?:\[from:[^\]\n]+\])?\s*开始[！!。]?", body.strip()))
    body = body.strip().replace("\r\n", "\n")
    node = re.match(r"^(?:\[from:[^\]\n]+\])?\[State Machine Task\]\nnode_id: (collect|tally)(?:\n|$)", body)
    return Delivery(session, recipient, sender, start, node[1] if sender == "bcs_state_machine" and node else "", body)


def tool_exchange(call, result):
    calls = call.get("tool_calls")
    if (call.get("role") != "assistant" or result.get("role") != "tool"
            or not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict)):
        return
    item = calls[0]
    fn = item.get("function")
    if (not item.get("id") or item["id"] != result.get("tool_call_id") or not isinstance(fn, dict)):
        return
    try:
        params = json.loads(fn["arguments"])
        output = json.loads(message_text(result.get("content")))
    except (KeyError, TypeError, ValueError):
        return
    if isinstance(params, dict) and isinstance(output, dict) and output.get("ok") is True:
        return fn.get("name"), params, output


def receipt_for(call, result, session):
    exchange = tool_exchange(call, result)
    if exchange and exchange[0] == "exec":
        return verified_command(exchange[1].get("command"), exchange[2], session)


def verified_command(text, receipt, session):
    if not isinstance(text, str) or not isinstance(receipt, dict) or receipt.get("ok") is not True:
        return
    try:
        argv = shlex.split(text)
    except ValueError:
        return
    if (len(argv) >= 3 and argv[0] == "cd" and argv[1].startswith("/")
            and argv[1].endswith("/workspaces/undercover-referee") and argv[2] == "&&"):
        argv = argv[3:]
    if argv[:2] != ["python3", SCRIPT] or len(argv) < 5 or argv.count("--session") != 1:
        return
    if (argv[argv.index("--session")+1:][:1] != [session] or receipt.get("session") != session):
        return
    return argv[2:], receipt


def command(action, session, *extra, text=""):
    return Move(action, shlex.join(["python3", SCRIPT, action, "--session", session, *extra]), text)


def init_arguments(origin, receipt):
    issued = receipt.get("init_command")
    if not isinstance(issued, str):
        return
    try:
        argv = shlex.split(issued)
    except ValueError:
        return
    allowed = {"--session", "--group", "--referee-uuid", "--human", "--bot", "--difficulty",
               "--undercover", "--max-rounds"}
    if argv[:2] != ["uc", "init"] or len(argv) % 2 or not set(argv[2::2]) <= allowed:
        return
    # Use only the roster certified by begin. Quote each argv item separately when issuing init.
    options = argv[2::2]
    for flag, value in (("--session", origin.session), ("--referee-uuid", origin.recipient),
                        ("--human", receipt.get("human_actor_id"))):
        if options.count(flag) != 1 or argv[3+2*options.index(flag)] != value:
            return
    return argv


def after_receipt(origin, args, receipt):
    action, phase = args[0], receipt.get("phase")
    sid = origin.session
    if action == "status" and args == ["status", "--session", sid]:
        if phase == "NO_GAME" and (origin.start or origin.sender == "bcs-system-message"):
            return command("begin", sid, "--referee-uuid", origin.recipient)
        if receipt.get("referee_uuid") != origin.recipient or origin.sender != origin.recipient:
            return
        if phase in ("FINISHED", "SPEAK_RUNNING", "PK_SPEAK_RUNNING", "VOTE_RUNNING", "PK_VOTE_RUNNING"):
            return Move("waiting", text="NO_REPLY")
        if phase in ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"):
            return command("open-vote", sid)
        if phase == "AWAIT_NEXT_ROUND" and isinstance(receipt.get("pending_ping"), str) and receipt["pending_ping"]:
            return command("render-ping", sid)
        if phase == "AWAIT_PK_SPEAK_START" or (phase == "AWAIT_NEXT_ROUND" and receipt.get("pending_ping", 1) is None):
            return command("open-round", sid)
    if action == "begin" and receipt.get("referee_uuid") == origin.recipient and receipt.get("human_present") is True:
        if origin.sender == "bcs-system-message" or (origin.start and receipt.get("human_actor_id") == origin.sender):
            init = init_arguments(origin, receipt)
            if init and origin.sender == "bcs-system-message":
                players = init[2::2].count("--bot") + 1
                spies = init[init.index("--undercover")+1] if "--undercover" in init else "1"
                return Move("opening", text=f"真人已入座。本局 {players} 人，{spies} 名卧底。" + OPENING)
            if init:
                return Move("init", shlex.join(["python3", SCRIPT, *init[1:]]))
    if (action == "init" and origin.start and receipt.get("referee_uuid") == origin.recipient
            and phase == "AWAIT_START" and args.count("--human") == 1
            and args[args.index("--human")+1:][:1] == [origin.sender]):
        seat, word = receipt.get("human_seat"), receipt.get("human_word")
        if type(seat) is int and seat > 0 and isinstance(word, str) and word.strip():
            return command("open-round", sid, text=f"你是 {seat} 号，你的词是【{word}】。")
    if action in ("open-round", "open-vote") and receipt.get("submitted") is True and receipt.get("run_id"):
        if action == "open-vote":
            return Move("vote-submitted", text="NO_REPLY")
        announcement = receipt.get("announcement")
        if isinstance(announcement, str) and announcement:
            return Move("round-submitted", text=announcement)


def winning_tally(result):
    if not result:
        return False
    args, receipt = result
    return (args[0] == "votes-set" and all(args.count(flag) == 1 for flag in ("--round", "--stage", "--attempt", "--json"))
            and receipt.get("phase") == "FINISHED" and receipt.get("verdict") == "finished")


def tally_move(origin, messages, result):
    args, receipt = result
    if winning_tally(result):
        return command("reveal", origin.session)
    if args != ["reveal", "--session", origin.session] or len(messages) < 4:
        return
    tally = receipt_for(messages[-4], messages[-3], origin.session)
    if not winning_tally(tally):
        return
    # Only the current tally's successful reveal authorizes publication of the private cards.
    text = finale_announcement(tally[1], receipt)
    if text:
        return command("finish", origin.session, text=text)


def finale_announcement(final, receipt):
    header, reason, seats = receipt.get("finale_header"), receipt.get("win_reason"), receipt.get("seats")
    if not isinstance(header, str) or not isinstance(reason, str) or not isinstance(seats, list) or not seats:
        return
    roles = {"civilian": "平民", "undercover": "卧底"}
    lines = [header, reason]
    counts = final.get("counts")
    if type(final.get("round")) is int and isinstance(counts, list) and counts and all(
        isinstance(item, dict) and type(item.get("seat")) is int and type(item.get("votes")) is int
        for item in counts
    ):
        totals = "，".join(f'{item["seat"]}号 {item["votes"]} 票' for item in counts)
        lines.append(f'第 {final["round"]} 轮最后一次开票，{totals}。')
    for seat in seats:
        if (not isinstance(seat, dict) or type(seat.get("seat")) is not int or seat.get("role") not in roles
                or not isinstance(seat.get("word"), str) or not isinstance(seat.get("player"), str)):
            return
        lines.append(f'{seat["seat"]}号{seat["player"]}：{roles[seat["role"]]}，词是【{seat["word"]}】。')
    return "\n".join(lines)


def eulogy_return(messages, index, *, exchange=tool_exchange, read_receipt=receipt_for):
    # BCN may send the worker's callback as a single [from:name] line. Bind it to the
    # immediately preceding, acknowledged native assignment in this OpenClaw conversation.
    content = message_text(messages[index].get("content")).strip()
    envelope, wrapped, body = content.partition("</GroupContext>")
    reply = re.fullmatch(r"\[from:([^\]\n]+)\][ \t]*(.+)", (body if wrapped else content).strip())
    if not reply or index < 6:
        return
    end = index
    if messages[end-1].get("role") == "assistant" and not messages[end-1].get("tool_calls"):
        end -= 1
    if end < 6:
        return
    status_call, status_result, ping_call, ping_result, assign_call, assign_result = messages[end-6:end]
    assignment = exchange(assign_call, assign_result)
    prior = exchange(status_call, status_result)
    if not prior or not assignment or assignment[0] != "bcs_assign_task" or not assignment[2].get("task_id"):
        return
    sid, manager = prior[2].get("session"), prior[2].get("referee_uuid")
    if not isinstance(sid, str) or not SESSION.fullmatch(sid) or not isinstance(manager, str) or not manager:
        return
    if wrapped:
        try:
            if (json.loads(header_value(envelope, "GroupContext.session_id")) != sid
                    or json.loads(header_value(envelope, "GroupContext.recipient")) != manager):
                return
        except ValueError:
            return
    sender, raw = reply.groups()
    status = read_receipt(status_call, status_result, sid)
    ping = read_receipt(ping_call, ping_result, sid)
    if (not status or status[0] != ["status", "--session", sid] or not ping or ping[0] != ["render-ping", "--session", sid]
            or status[1].get("phase") != "AWAIT_NEXT_ROUND" or status[1].get("pending_ping") != sender):
        return
    data = ping[1]
    if (data.get("kind") != "eulogy" or data.get("target_bot") != sender or type(data.get("seat")) is not int
            or not isinstance(data.get("message"), str) or not data["message"] or assignment[1] !=
            {"target_bot": sender, "message": data["message"]} or not isinstance(status[1].get("round"), str)):
        return
    origin = Delivery(sid, manager, sender, False, "", raw)
    current = messages[index+1:]
    if not current:
        return command("status", sid)
    # A delayed or superseded callback cannot authorize a new round.
    now = read_receipt(*current[:2], sid) if len(current) >= 2 else None
    if (not now or now[0] != ["status", "--session", sid] or now[1].get("referee_uuid") != manager
            or now[1].get("round") != status[1]["round"] or now[1].get("phase") != "AWAIT_NEXT_ROUND"
            or now[1].get("pending_ping") != sender):
        return
    mask_args = ["--seat", str(data["seat"]), "--text="+raw]
    if len(current) == 2:
        return command("mask", sid, *mask_args)
    masked = read_receipt(*current[2:4], sid) if len(current) >= 4 else None
    if (not masked or masked[0] != ["mask", "--session", sid, *mask_args] or masked[1].get("seat") != data["seat"]
            or not isinstance(masked[1].get("text"), str) or not isinstance(masked[1].get("label"), str)):
        return
    if len(current) == 4:
        return command("open-round", sid, text=f'{masked[1]["label"]}的遗言：「{masked[1]["text"]}」')
    opened = read_receipt(*current[4:6], sid) if len(current) == 6 else None
    if opened and opened[0] == ["open-round", "--session", sid]:
        return after_receipt(origin, *opened)


def offered_tools(data):
    tools = data.get("tools")
    if not isinstance(tools, list) or data.get("tool_choice") not in (None, "auto"):
        return set()
    return {t["function"]["name"] for t in tools if isinstance(t, dict) and t.get("type") == "function"
            and isinstance(t.get("function"), dict) and isinstance(t["function"].get("name"), str)}


def next_move(data):
    offered = offered_tools(data)
    if "exec" not in offered:
        return
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages or not all(isinstance(m, dict) for m in messages):
        return
    index = next((n for n in reversed(range(len(messages))) if messages[n].get("role") == "user"), None)
    if index is None:
        return
    user = messages[index]
    origin = delivery(user.get("content"))
    if not origin:
        return eulogy_return(messages, index)
    if (origin.sender not in ("bcs-system-message", origin.recipient) and not origin.start and not origin.node):
        return
    if messages[-1] is user:
        if origin.node:
            parsed = submission(origin.body, origin.node)
            if parsed:
                action, args = parsed
                return command(action, origin.session, *args)
            return
        return command("status", origin.session)
    if len(messages) >= 2:
        result = receipt_for(messages[-2], messages[-1], origin.session)
        if result:
            if not origin.node:
                args, receipt = result
                if (args == ["render-ping", "--session", origin.session] and origin.sender == origin.recipient
                        and "bcs_assign_task" in offered and len(messages) >= 4 and receipt.get("kind") == "eulogy"):
                    status = receipt_for(messages[-4], messages[-3], origin.session)
                    target, message = receipt.get("target_bot"), receipt.get("message")
                    if (status and status[0] == ["status", "--session", origin.session]
                            and status[1].get("referee_uuid") == origin.recipient
                            and status[1].get("phase") == "AWAIT_NEXT_ROUND" and target == status[1].get("pending_ping")
                            and isinstance(target, str) and target and isinstance(message, str) and message):
                        return Move("assign-eulogy", assignment={"target_bot": target, "message": message})
                return after_receipt(origin, *result)
            args, receipt = result
            expected = "votes-set" if origin.node == "tally" else "speeches-set"
            if args[0] == expected:
                narration = public_summary(origin.node, receipt)
                if narration:
                    return Move("node-summary", text=narration)
            if origin.node == "tally":
                return tally_move(origin, messages, result)


def completion(data, move, *, model="local/referee-continuation"):
    """Return an OpenAI-compatible local reply. OpenClaw executes each tool call itself."""
    key = json.dumps(data["messages"][-1], sort_keys=True) + move.name
    call_digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    base = {"id": "chatcmpl-local-" + call_digest, "model": model, "created": int(time.time())}
    message = {"role": "assistant", "content": move.text or None}
    chunks = [({"role": "assistant", "content": move.text}, None)]
    finish = "stop"
    if move.command or move.assignment:
        name = "bcs_assign_task" if move.assignment else "exec"
        arguments = move.assignment or {"command": move.command}
        tool = {"id": "call_" + call_digest, "type": "function", "function": {
            "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}
        message["tool_calls"] = [tool]
        chunks.append(({"tool_calls": [{"index": 0, **tool}]}, None))
        finish = "tool_calls"
    if not data.get("stream"):
        response = {**base, "object": "chat.completion",
                    "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        return "application/json", json.dumps(response, ensure_ascii=False).encode()
    chunks.append(({}, finish))
    base["object"] = "chat.completion.chunk"
    lines = [json.dumps({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]},
                        ensure_ascii=False) for delta, reason in chunks]
    return "text/event-stream", "".join("data: " + line + "\n\n" for line in [*lines, "[DONE]"]).encode()
