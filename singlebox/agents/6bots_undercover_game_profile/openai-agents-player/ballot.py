"""Ground a private ballot in the public speech history of this vote node."""

from dataclasses import dataclass
import json
import re


@dataclass(frozen=True)
class Clue:
    seat: int
    turn: str
    text: str


def public_clues(history: object) -> dict[str, Clue]:
    clues = {}
    for entry in history if isinstance(history, list) else []:
        if not isinstance(entry, dict):
            continue
        speeches = entry.get("speeches")
        if isinstance(speeches, dict):
            speeches = [
                {"seat": seat, "text": value.get("display") if isinstance(value, dict) else value}
                for seat, value in speeches.items()
            ]
        round_number = entry.get("round")
        stage = "pk" if entry.get("stage") == "pk" else "regular"
        # Unnumbered histories still contain usable descriptions, but cannot
        # establish that two statements were made on different turns.
        turn = f"{round_number if type(round_number) is int else '?'}.{stage}"
        for speech in speeches if isinstance(speeches, list) else []:
            if not isinstance(speech, dict) or not isinstance(speech.get("text"), str):
                continue
            seat = str(speech.get("seat", ""))
            statement = speech["text"].strip()
            if re.fullmatch(r"[1-9][0-9]{0,2}", seat) and any(c.isalnum() for c in statement):
                key = f"E{len(clues) + 1}"
                clues[key] = Clue(int(seat), turn, statement)
    return clues


def sparse_turn(clues: dict[str, Clue]) -> bool:
    return len({c.turn for c in clues.values()}) == 1 and len({c.seat for c in clues.values()}) <= 2


def ballot_instructions(clues: dict[str, Clue], choices: tuple[int, ...]) -> str:
    if sparse_turn(clues):
        statements = {ref: clue.text for ref, clue in clues.items()}
        return (
            "给描述排序，从最符合给定物品到最不符合排列所有引文。"
            "把贴切、典型的描述放在最前，把冲突最大的描述放在最后。"
            '只返回 {"most_to_least":[...]}。数组中的元素只能是引文编号字符串。'
            "不要抄写描述正文。以下编号各写一次："
            + "、".join(statements) + "。\n" + json.dumps(statements, ensure_ascii=False)
        )
    by_seat: dict[int, list[dict[str, str]]] = {}
    for ref, clue in clues.items():
        by_seat.setdefault(clue.seat, []).append({"ref": ref, "turn": clue.turn, "text": clue.text})
    return (
        "先逐席比较同一人的常规轮与 PK 发言，再对照自己的词和其他人的描述。"
        "提交只含 lead 和 context 两个字段的私下 JSON 对象。lead 填最可疑的那条引文编号，"
        "程序会投给它的作者。若同一人在两个不同回合的描述真正矛盾，context 填他的另一条引文编号。"
        "若 lead 偏离其他人的共同描述，context 填另一席可作对照的引文编号。"
        "若 lead 与本人词牌的具体特征相悖，context 填 null。"
        "缺少细节、换角度和不同场景本身不是矛盾。不要把先投谁、说话长短当证据。"
        "只填现有引文编号，不写座位号和推理过程。可用作 lead 的编号："
        + "、".join(ref for ref, clue in clues.items() if clue.seat in choices)
        + "。按席位排列的公开引文如下。\n"
        + json.dumps(by_seat, ensure_ascii=False)
    )


def resolve_ballot(draft: str, choices: tuple[int, ...], clues: dict[str, Clue]) -> tuple[int, str, list[str]]:
    """Check source ownership and turn relationships before publishing the seat."""
    # Some chat models wrap their private JSON in one Markdown code block.
    if not isinstance(draft, str):
        raise ValueError("vote_evidence_json")
    lines = draft.strip().splitlines()
    if len(lines) >= 3 and lines[0].lower() in {"```", "```json"} and lines[-1] == "```":
        draft = "\n".join(lines[1:-1])
    try:
        ballot = json.loads(draft)
    except ValueError:
        raise ValueError("vote_evidence_json") from None
    if not isinstance(ballot, dict):
        raise ValueError("vote_evidence_json")
    if sparse_turn(clues):
        ranked = ballot.get("most_to_least")
        if (not isinstance(ranked, list) or len(ranked) != len(clues)
                or any(not isinstance(ref, str) for ref in ranked) or set(ranked) != set(clues)):
            raise ValueError("vote_evidence_ranking")
        against = next((ref for ref in reversed(ranked) if clues[ref].seat in choices), None)
        if against is None:
            raise ValueError("vote_target")
        seat = clues[against].seat
        contrast = next((ref for ref in ranked if clues[ref].seat != seat), None)
        return seat, "card", [against, contrast] if contrast else [against]
    lead, context = ballot.get("lead"), ballot.get("context")
    if "context" not in ballot or not isinstance(lead, str) or lead not in clues:
        raise ValueError("vote_evidence_refs")
    first = clues[lead]
    if first.seat not in choices:
        raise ValueError("vote_target")
    if context is None:
        return first.seat, "card", [lead]
    if not isinstance(context, str) or context not in clues:
        raise ValueError("vote_evidence_refs")
    other = clues[context]
    if other.seat != first.seat:
        return first.seat, "comparison", [lead, context]
    if first.turn == other.turn or "?" in first.turn or "?" in other.turn:
        raise ValueError("vote_evidence_turn")
    return first.seat, "contradiction", [lead, context]
