"""Game decisions and validation, independent of BCN and DSPy."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal, Protocol


@dataclass(frozen=True)
class Card:
    seat: int
    word: str = field(repr=False)


@dataclass(frozen=True)
class Task:
    kind: Literal["speech", "vote", "ready", "eulogy", "prepare"]
    round: int
    card: Card | None  # The two neutral acknowledgements don't carry a card.
    pk: bool = False
    limit: int = 25
    instruction: str = field(default="", repr=False)
    evidence: str = field(default="", repr=False)
    candidates: tuple[int, ...] = ()
    abstain: bool = False

    @property
    def position(self) -> tuple[int, int]:
        phase = {"speech": 0, "ready": 1, "vote": 2, "eulogy": 6, "prepare": 6}
        return self.round, phase[self.kind] + (3 if self.pk else 0)


class Player(Protocol):
    async def answer(self, task: Task) -> str: ...


def violation(task: Task, text: str) -> str | None:
    """Return only a correction hint, never a rejected candidate or the card."""
    if not isinstance(text, str) or not text or text.strip() != text:
        return "只输出非空正文，首尾不要空白"
    if len(text) > task.limit:
        return f"缩短到{task.limit}字以内"
    if task.kind == "vote":
        if text == "我弃权" and task.abstain and not task.pk:
            return None
        if text not in {f"我投{n}号" for n in task.candidates}:
            return "按合法选项原样投票，不能自投或加解释"
        return None
    if len(text.splitlines()) != 1 or not text.isprintable():
        return "只输出一行，禁用控制字符"
    if re.search(r"[。！？!?].|^([【「『\[{\"#@]|发言[：:]|我投\d+号|我弃权)", text):
        return "只说一句，不加前缀、引号、票号或解释"
    if task.card:
        normalized = unicodedata.normalize("NFKC", text).casefold()
        word = unicodedata.normalize("NFKC", task.card.word).casefold()
        if (
            word in normalized
            or all(c in normalized for c in word)
            or any(word[i : i + 2] in normalized for i in range(len(word) - 1))
        ):
            return "换个角度，不得透露本人的词、连续两字或拆字"
    return None
