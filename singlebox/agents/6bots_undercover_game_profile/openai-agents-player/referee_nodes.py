"""Read BCN inputs for the postgame audit. No command execution or manager decisions."""
from dataclasses import dataclass
import json
import re

SESSION = re.compile(r"bcs_grp_[A-Za-z0-9_-]+:[A-Za-z0-9_-]+")


@dataclass(frozen=True)
class Delivery:
    session: str
    recipient: str
    node: str
    body: str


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
            or not recipient or sender != "bcs_state_machine" or header_value(routing, "- 你的角色") != "manager"):
        return
    body = body.strip().replace("\r\n", "\n")
    node = re.match(r"^(?:\[from:[^\]\n]+\])?\[State Machine Task\]\nnode_id: (collect|tally)(?:\n|$)", body)
    if node:
        return Delivery(session, recipient, node[1], body)


def submission(body, node):
    action, parent = {"collect": ("speeches-set", "speak"), "tally": ("votes-set", "vote")}[node]
    parts = re.split(r"(?m)^(\[(?:Input|Upstream Outputs|Instruction)\])$", body)
    if parts[1::2] != ["[Input]", "[Upstream Outputs]", "[Instruction]"]:
        return
    inputs, parents, instruction = parts[2::2]
    try:
        facts = json.loads(inputs)
    except ValueError:
        return
    scope = re.findall(r"undercover\.py " + action + r" --session '<当前会话ID>' --round ([1-9]\d*)"
                       r" --stage (regular|pk) --attempt ([1-9]\d*) --json '<JSON>'", instruction)
    if len(scope) != 1 or not isinstance(facts, dict) or facts.get("game") != "谁是卧底":
        return
    round_no, stage, attempt = scope[0]
    if type(facts.get("round")) is not int or str(facts["round"]) != round_no:
        return
    # BCN separates direct parents with a blank line. Preserve each artifact, including
    # multiline HumanInput JSON. The referee also validates the complete seat set and attempt.
    labeled = re.split(r"(?:\A|\n\n)\[" + parent + r"_([1-9]\d*)\]\n", parents.strip("\n"))
    if labeled[0] or len(labeled) < 3:
        return
    records = {}
    for seat, artifact in zip(labeled[1::2], labeled[2::2]):
        if seat in records or not artifact.strip() or re.search(r"(?m)^\[(?:speak|vote)_\d+\]$", artifact):
            return
        records[seat] = artifact
    return action, ["--round", round_no, "--stage", stage, "--attempt", attempt,
                    "--json", json.dumps(records, ensure_ascii=False)]


def adjudicate_text(rules, state, seat, raw):
    """Apply both checks used by votes-set. Overlength alone does not void a ballot."""
    limit = rules["VOTE_MAX_CHARS"]
    _, violation = rules["check_text"](state, seat, raw, limit)
    target, note = rules["parse_vote"](state, seat, raw)
    if violation and violation != f"超过 {limit} 字":
        target, note = None, "投票内容违规，本票作废"
    return target, note, violation
