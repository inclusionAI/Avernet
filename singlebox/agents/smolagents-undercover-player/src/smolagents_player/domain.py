"""Transport-independent player tasks and observable output constraints."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

READY_TEXT = "投票开始，请大家投出一票，等待主持人公布结果。"
BALLOT_PATTERN = re.compile(r"我投([1-9]\d*)号")


@dataclass(frozen=True)
class PlayerTask:
    kind: Literal["speech", "vote", "ready", "eulogy"]
    node_id: str
    instruction: str
    public_input: str
    upstream: str
    seat: int
    word: str
    max_chars: int
    allowed_targets: tuple[int, ...] = ()
    allow_abstain: bool = True


@dataclass(frozen=True)
class PlayerAnswer:
    text: str
    requests: int
    input_tokens: int
    output_tokens: int


class Player(Protocol):
    async def answer(self, task: PlayerTask) -> PlayerAnswer: ...


def speech_error(text: str, task: PlayerTask) -> str | None:
    """Mirror the referee's own-word checks; semantic bluntness is not machine-proven."""
    if not isinstance(text, str) or not text.strip() or text != text.strip():
        return "Return one non-empty sentence without leading/trailing whitespace."
    if "\n" in text or "\r" in text:
        return "Return one single-line sentence."
    word = task.word
    if word and (
        word in text
        or any(word[i : i + 2] in text for i in range(len(word) - 1))
        or all(ch in text for ch in word)
    ):
        return "The sentence reveals the private word or its consecutive/split characters."
    if len(text) > task.max_chars:
        return f"The sentence exceeds {task.max_chars} characters."
    return None


def ballot_error(text: str, task: PlayerTask) -> str | None:
    """Keep ballots parseable by the referee's legacy text parser."""
    if not isinstance(text, str) or not text.strip() or text != text.strip():
        return "Return one ballot without leading/trailing whitespace."
    if "\n" in text or "\r" in text:
        return "Return one single-line ballot."
    if len(text) > task.max_chars:
        return f"The ballot exceeds {task.max_chars} characters."
    if text == "我弃权":
        if task.allow_abstain:
            return None
        return "Abstention is forbidden for this PK vote."
    match = BALLOT_PATTERN.fullmatch(text)
    if not match:
        return "Ballot must be exactly '我投N号' (Arabic numeral) or '我弃权' when allowed."
    target = int(match[1])
    if target == task.seat:
        return "Do not vote for yourself."
    if target not in task.allowed_targets:
        return f"Choose one of the legal seats: {list(task.allowed_targets)}."
    return None


def format_ballot(target: int | None) -> str:
    return "我弃权" if target is None else f"我投{target}号"
