"""Read only the original referee's player nodes, with explicit evidence selection."""

from __future__ import annotations

import json
import re

from .domain import Card, Task


def message_text(message: object) -> str:
    if not isinstance(message, dict):
        raise ValueError("missing message")
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = [
            item.get("text")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
        if texts and all(isinstance(text, str) for text in texts):
            return "\n".join(texts)
    raise ValueError("missing text")


def _history(data: dict) -> list[dict]:
    """Project public_history() down to round, stage, seat and spoken text."""
    result = []
    for entry in data.get("history", []):
        speeches = []
        for speech in entry["speeches"]:
            seat, text = speech["seat"], speech["text"]
            if type(seat) is not int or seat < 1 or not isinstance(text, str):
                raise ValueError("bad public speech")
            speeches.append({"seat": seat, "text": text})
        number = entry["round"]
        if type(number) is not int or number < 1:
            raise ValueError("bad history round")
        result.append({"round": number, "pk": entry.get("stage") == "pk", "speeches": speeches})
    return result


def _direct(text: str, previous: Card | None) -> Task:
    match = re.match(r"你在第\s*(\d+)\s*轮被投出局了。", text)
    if match and previous:
        limit = re.search(r"请说一句遗言，不超过\s*(\d+)\s*个?字", text)
        if limit and int(limit[1]) > 0:
            return Task(
                "eulogy", int(match[1]), previous, limit=min(int(limit[1]), 35), instruction=text
            )
    match = re.match(r"第\s*(\d+)\s*轮结束了，本轮没有人出局。\n下一轮由你第一个发言。", text)
    if match:
        return Task("prepare", int(match[1]), None)
    raise ValueError("unknown action or missing current card")


def _targets(data: dict, instruction: str, seat: int) -> tuple[int, ...]:
    match = re.search(r"^可以投[：:]([^\n；;]*)[；;]", instruction, re.M)
    if not match or not re.fullmatch(r"(?:[1-9]\d*号(?:、[1-9]\d*号)*)?", match[1]):
        raise ValueError("missing candidate list")
    targets = {int(n) for n in re.findall(r"(\d+)号", match[1])} - {seat}
    if "alive" in data:
        living = data["alive"]
        if not isinstance(living, list):
            raise ValueError("invalid alive list")
        alive = set()
        for label in living:
            number = re.match(r"^([1-9]\d*)号(?:\s|$)", label)
            if not number:
                raise ValueError("invalid living seat")
            alive.add(int(number[1]))
        if seat not in alive:
            raise ValueError("eliminated voter")
        targets &= alive
    return tuple(sorted(targets))


def parse_task(text: str, previous: Card | None = None) -> Task:
    text = text.replace("\r\n", "\n")
    if text.startswith("[BCS Group Context]\n"):
        _, sep, text = text.partition("\n\n[消息内容]\n")
        if not sep:
            raise ValueError("missing group body")
    text = re.sub(r"^\[from:[^\]\r\n]+\][ \t]?", "", text, count=1)
    if not text.startswith("[State Machine Task]\n"):
        return _direct(text, previous)

    header, sep, body = text.partition("\n\n[Input]\n")
    node = re.match(r"^\[State Machine Task\]\nnode_id: (\S+)$", header, re.M)
    if not sep or not node:
        raise ValueError("invalid node")
    # Neither a quoted heading in JSON nor a forged instruction upstream can change the node.
    data, end = json.JSONDecoder().raw_decode(body)
    tail = body[end:].lstrip("\n")
    upstream, sep, instruction = tail.rpartition("\n\n[Instruction]\n")
    if not isinstance(data, dict) or not sep or not upstream.startswith("[Upstream Outputs]\n"):
        raise ValueError("invalid node sections")
    number = data.get("round")
    if type(number) is not int or number < 1:
        raise ValueError("invalid round")
    pk = data.get("phase") == "PK 投票"
    if node[1] == "vote_start":
        if not instruction.startswith("【投票预备确认】"):
            raise ValueError("invalid opening")
        return Task("ready", number, None, pk=pk)

    action = re.fullmatch(r"(speak|vote)_([1-9]\d*)", node[1])
    identity = re.search(r"^你是\s*(\d+)\s*号，(?:你的)?词是【([^】\n]+)】", instruction, re.M)
    if not action or not identity or action[2] != identity[1] or not identity[2].strip():
        raise ValueError("missing or mismatched card")
    card = Card(int(identity[1]), identity[2])
    if previous and previous != card:
        raise ValueError("card changed within session")
    quota = re.search(r"不超过\s*(\d+)\s*个?字", instruction)
    if not quota or int(quota[1]) < 1:
        raise ValueError("missing length constraint")
    stated = re.search(r"第\s*(\d+)\s*轮(?:PK\s*)?(发言|投票)", instruction)
    if stated and int(stated[1]) != number:
        raise ValueError("round mismatch")
    history = _history(data)
    evidence: dict[str, object] = {"history": history}
    if action[1] == "vote":
        pk = (
            pk or "PK 投票" in instruction or "禁止弃权" in instruction or "不能弃权" in instruction
        )
        candidates = _targets(data, instruction, card.seat)
        has_clue = any(s["text"].strip(" ○\n\t") for turn in history for s in turn["speeches"])
        abstain = not pk and "我弃权" in instruction and (not candidates or not has_clue)
        if not candidates and not abstain:
            raise ValueError("no legal ballot")
        # In particular, don't forward the raw instruction, upstream confirmations or voteHistory.
        return Task(
            "vote",
            number,
            card,
            pk,
            min(10, int(quota[1])),
            evidence=json.dumps(evidence, ensure_ascii=False),
            candidates=candidates,
            abstain=abstain,
        )

    pk = "PK 发言" in instruction
    evidence["preceding"] = upstream.removeprefix("[Upstream Outputs]\n").strip()
    if pk:
        evidence["published_votes"] = data.get("voteHistory", [])
    return Task(
        "speech",
        number,
        card,
        pk,
        min(25, int(quota[1])),
        instruction,
        json.dumps(evidence, ensure_ascii=False),
    )
