"""Ask the configured model which referee action to take; bind parameters only after it answers."""
import json

from referee_turn import Move, delivery, eulogy_return, next_move, offered_tools, receipt_for, tool_exchange


# Examples describe the original skill. Every request offers the same examples for
# its type of receipt, including the cases whose phase or sender differs.
EXAMPLES = (
    ("created", "none", {}, "status"), ("start", "none", {}, "status"),
    ("echo", "none", {}, "status"), ("worker-reply", "none", {}, "status"),
    ("collect", "none", {}, "speeches-set"), ("tally", "none", {}, "votes-set"),
    ("created", "status", {"phase": "NO_GAME"}, "begin"), ("start", "status", {"phase": "NO_GAME"}, "begin"),
    ("echo", "status", {"phase": "AWAIT_VOTE_START"}, "open-vote"),
    ("echo", "status", {"phase": "AWAIT_PK_VOTE_START"}, "open-vote"),
    ("echo", "status", {"phase": "AWAIT_PK_SPEAK_START"}, "open-round"),
    ("echo", "status", {"phase": "AWAIT_NEXT_ROUND", "pending_ping": True}, "render-ping"),
    ("echo", "status", {"phase": "AWAIT_NEXT_ROUND", "pending_ping": False}, "open-round"),
    ("worker-reply", "status", {"phase": "AWAIT_NEXT_ROUND", "pending_ping": True}, "mask"),
    ("echo", "status", {"phase": "SPEAK_RUNNING"}, "wait"), ("echo", "status", {"phase": "FINISHED"}, "wait"),
    ("created", "begin", {"human_present": True}, "publish"), ("start", "begin", {"human_present": True}, "init"),
    ("start", "init", {"phase": "AWAIT_START"}, "open-round"),
    ("start", "open-round", {"submitted": True}, "publish"), ("echo", "open-vote", {"submitted": True}, "wait"),
    ("collect", "speeches-set", {"phase": "AWAIT_VOTE_START"}, "publish"),
    ("tally", "votes-set", {"phase": "FINISHED", "verdict": "finished"}, "reveal"),
    ("tally", "votes-set", {"phase": "AWAIT_PK_SPEAK_START", "verdict": "pk"}, "publish"),
    ("tally", "votes-set", {"phase": "AWAIT_NEXT_ROUND", "verdict": "continue"}, "publish"),
    ("tally", "reveal", {}, "finish"), ("tally", "finish", {}, "wait"),
    ("echo", "render-ping", {}, "assign-eulogy"), ("echo", "assign-eulogy", {}, "wait"),
    ("worker-reply", "mask", {}, "open-round"),
)
ACTIONS = sorted({row[3] for row in EXAMPLES})
PHASES = {fields["phase"] for _, _, fields, _ in EXAMPLES if "phase" in fields}
PHASES.update(("PK_SPEAK_RUNNING", "VOTE_RUNNING", "PK_VOTE_RUNNING"))
# Stock phase names distinguish the activity as well as regular/PK play.
ACTIVITY = {
    "AWAIT_PK_SPEAK_START": "The tied candidates have not given their PK speeches yet.",
    "AWAIT_PK_VOTE_START": "The tied candidates have finished their PK speeches. The next activity is a ballot.",
    "AWAIT_VOTE_START": "All regular speeches are complete. A regular ballot is due.",
    "PK_SPEAK_RUNNING": "The runoff speeches are in progress.",
    "PK_VOTE_RUNNING": "The runoff ballot is in progress.",
    "SPEAK_RUNNING": "The regular speeches are in progress.",
    "VOTE_RUNNING": "The regular ballot is in progress.",
}
PUBLISH = {"opening", "node-summary", "round-submitted"}


def observation(data):
    if "exec" not in offered_tools(data):
        return None
    messages = data.get("messages")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        return None
    index = next((i for i in reversed(range(len(messages))) if messages[i].get("role") == "user"), None)
    if index is None:
        return None
    origin = delivery(messages[index].get("content"))
    if origin:
        session = origin.session
        if origin.node:
            source = origin.node
        elif origin.start:
            source = "start"
        elif origin.sender == origin.recipient:
            source = "echo"
        elif origin.sender == "bcs-system-message":
            source = "created"
        else:
            return None
    else:
        # A bare callback carries no new session envelope. Require the matching
        # acknowledged assignment before treating any of its text as a game event.
        if not eulogy_return(messages, index):
            return None
        source = "worker-reply"
        session = None
    facts = {"source": source, "last": "none"}
    current = messages[index + 1:]
    if not current:
        return facts
    if len(current) < 2:
        raise ValueError("Missing matching referee tool receipt")
    call, result = current[-2:]
    exchange = tool_exchange(call, result)
    if not exchange:
        raise ValueError("Unconfirmed referee tool receipt")
    name, _, payload = exchange
    if name == "bcs_assign_task" and payload.get("task_id"):
        return {**facts, "last": "assign-eulogy"}
    verified = receipt_for(call, result, session or payload.get("session"))
    if not verified:
        raise ValueError("Referee receipt does not match the current session")
    args, payload = verified
    last = args[0]
    if last not in {row[1] for row in EXAMPLES}:
        raise ValueError("Unsupported referee receipt")
    facts["last"] = last
    # Send only categorical facts. Private cards, player text, IDs and CLI arguments
    # remain with the native referee and are never copied into the decision prompt.
    phase = payload.get("phase")
    if last in ("status", "init", "speeches-set", "votes-set") and isinstance(phase, str) and phase in PHASES:
        facts["phase"] = phase
    if last == "status" and payload.get("phase") == "AWAIT_NEXT_ROUND":
        facts["pending_ping"] = bool(payload.get("pending_ping"))
    if last == "votes-set" and payload.get("verdict") in ("finished", "pk", "continue"):
        facts["verdict"] = payload["verdict"]
    if last in ("open-round", "open-vote") and isinstance(payload.get("submitted"), bool):
        facts["submitted"] = payload["submitted"]
    if last == "begin" and isinstance(payload.get("human_present"), bool):
        facts["human_present"] = payload["human_present"]
    return facts


def describe(facts):
    activity = ACTIVITY.get(facts.get("phase")) if facts["last"] == "status" else None
    return json.dumps({**facts, "activity": activity} if activity else facts)


def decision_request(model, facts):
    rules = ("You are the Undercover referee. Choose the next action for this activation, using the latest "
             "completed tool and its verified facts. Publish presents the stock referee's public output. "
             "Wait ends this activation without a tool. Return one JSON object with the field action.")
    if facts["last"] == "status":
        rules += (" The open-round action opens speeches, including speeches by tied candidates. "
                  "The open-vote action opens a ballot after the speeches. A running activity waits.")
    messages = [{"role": "system", "content": rules}]
    for source, last, fields, action in EXAMPLES:
        if last == facts["last"]:
            messages.extend((
                {"role": "user", "content": describe({"source": source, "last": last, **fields})},
                {"role": "assistant", "content": json.dumps({"action": action})},
            ))
    messages.append({"role": "user", "content": describe(facts)})
    schema = {"type": "object", "properties": {"action": {"type": "string", "enum": ACTIONS}},
              "required": ["action"], "additionalProperties": False}
    return {"model": model, "messages": messages, "temperature": 0, "reasoning_effort": "none",
            "max_tokens": 80, "stream": False, "response_format": {"type": "json_schema", "json_schema": {
                "name": "referee_decision", "strict": True, "schema": schema}}}


def bind_decision(data, answer):
    if not isinstance(answer, dict) or set(answer) != {"action"} or answer["action"] not in ACTIONS:
        raise ValueError("Invalid referee model action")
    choice = answer["action"]
    if choice == "wait":
        return Move("waiting", text="NO_REPLY")
    # An action other than wait needs the same authority that the stock receipt
    # grants. This check cannot supply or substitute a choice on the model's behalf.
    move = next_move(data)
    if move and choice == ("publish" if move.name in PUBLISH else move.name):
        return move
    raise ValueError("Model action is not authorized by this delivery and tool receipt")
