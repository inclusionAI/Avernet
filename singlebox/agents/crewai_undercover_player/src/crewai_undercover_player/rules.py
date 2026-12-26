"""Strict rule validation, normalization, and safe fallback aligned with undercover.py."""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import BaseModel

SPEECH_MAX_CHARS = 25
VOTE_MAX_CHARS = 10
EULOGY_MAX_CHARS = 35
READY_MAX_CHARS = 15

VOTE_START_EXACT_TEXT = "投票开始，请大家投出一票，等待主持人公布结果。"

STRICT_VOTE_PATTERN = re.compile(r"^我投([1-9][0-9]*)号$")

META_LEAK_PHRASES = (
    "我的词",
    "我拿到的是",
    "我的词语",
    "我是卧底",
    "我是平民",
    "平民词",
    "卧底词",
)

EULOGY_FORBIDDEN_PHRASES = (
    "跟我理解的不一样",
    "我的那个不是这样",
    "和我的不一样",
    "跟我那个不一样",
) + META_LEAK_PHRASES

_PREFIX_CLEAN_RE = re.compile(
    r"^(?:(?:第\s*\d+\s*轮)?\s*(?:发言|PK发言|遗言|投票|回复|答案|回答|输出)\s*[:：]\s*|"
    r"\d+\s*号\s*[:：]\s*)"
)
_WRAPPING_QUOTES = (
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ('"', '"'),
    ("'", "'"),
    ("《", "》"),
)

_SAFE_SPEECH_FALLBACKS = (
    "日常里经常能碰到，留心看挺容易认出来。",
    "平时生活里很常见，大多时候顺手就能用到。",
    "不同人接触它的时机不太一样，画面挺鲜明。",
    "提起它脑子里立刻有生活场景，不算陌生。",
    "用过或见过的人不少，细节各自感受有差别。",
)

_SAFE_EULOGY_FALLBACKS = (
    "前面几位的说法前后有点对不上，大家再细品。",
    "有位玩家的描述和场上多数人节奏不太合拍。",
    "听完这几轮总觉得有处细节很跳脱，留心核对。",
)

_SAFE_READY_FALLBACKS = (
    "准备好了，来吧！",
    "随时可以开始。",
    "我准备好了。",
)


class ValidationResult(BaseModel):
    """Result of validating a speech, eulogy, or ready line."""

    valid: bool
    text: str
    reason: str = ""


class VoteValidationResult(BaseModel):
    """Result of validating a vote string against strict referee-compatible rules."""

    valid: bool
    text: str
    abstain: bool = False
    target_seat: int | None = None
    reason: str = ""


def bigrams(word: str) -> list[str]:
    """Return every consecutive 2-character substring of word (matches undercover.py)."""
    return [word[i : i + 2] for i in range(len(word) - 1)]


def normalize_single_line(raw: str) -> str:
    """Clean markdown fences, outer quotes, prefixes, and multiline breaks into one line."""
    text = raw.strip()
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = " ".join(line.strip() for line in lines if line.strip())
    else:
        text = " ".join(line.strip() for line in text.splitlines() if line.strip())

    changed = True
    while changed and text:
        changed = False
        cleaned = _PREFIX_CLEAN_RE.sub("", text).strip()
        if cleaned != text:
            text = cleaned
            changed = True
        for left, right in _WRAPPING_QUOTES:
            if len(text) >= 2 and text.startswith(left) and text.endswith(right):
                text = text[len(left) : len(text) - len(right)].strip()
                changed = True
    return text.strip()


def check_word_leak(text: str, own_word: str) -> str | None:
    """Check exact word, consecutive 2-char bigrams, split-char coverage, and meta leakage.

    Aligned 1:1 with undercover.py::check_text so zero own-word leakage reaches the referee.
    """
    word = own_word.strip()
    if word:
        if word in text or (word.isascii() and word.lower() in text.lower()):
            return "说出了自己的词"
        grams = bigrams(word)
        if any(gram in text for gram in grams):
            return "说出了自己词里连续的两个字"
        if len(word) > 1 and all(ch in text for ch in word):
            return "把自己的词拆开说了"
        if not word.isascii():
            # Reject obvious ASCII/English leaks when word is Chinese and output has long Latin text
            pass

    for phrase in META_LEAK_PHRASES:
        if phrase in text:
            return f"包含禁止的元信息「{phrase}」"

    return None


def validate_speech(
    text: str,
    own_word: str,
    max_chars: int = SPEECH_MAX_CHARS,
    *,
    is_pk: bool = False,
) -> ValidationResult:
    """Strictly validate a speech string without mutating its length."""
    if not text or not text.strip():
        return ValidationResult(valid=False, text=text, reason="发言不能为空")
    if "\n" in text or "\r" in text:
        return ValidationResult(valid=False, text=text, reason="发言必须为单行")
    if text != text.strip():
        return ValidationResult(valid=False, text=text, reason="发言不能包含首尾空白")

    leak = check_word_leak(text, own_word)
    if leak is not None:
        return ValidationResult(valid=False, text=text, reason=leak)

    if len(text) > max_chars:
        return ValidationResult(
            valid=False,
            text=text,
            reason=f"超过 {max_chars} 字（当前 {len(text)} 字）",
        )

    if not is_pk and STRICT_VOTE_PATTERN.match(text):
        return ValidationResult(valid=False, text=text, reason="常规发言不能输出投票格式")

    return ValidationResult(valid=True, text=text)


def parse_strict_vote(
    text: str,
    own_seat: int,
    allowed_seats: Sequence[int],
    *,
    allow_abstain: bool = True,
    own_word: str = "",
    max_chars: int = VOTE_MAX_CHARS,
) -> VoteValidationResult:
    """Validate strict vote output: ONLY '我投N号' (ASCII digits) or '我弃权'."""
    if not text or not text.strip():
        return VoteValidationResult(valid=False, text=text, reason="投票内容为空")
    if "\n" in text or "\r" in text:
        return VoteValidationResult(valid=False, text=text, reason="投票必须为单行")
    if text != text.strip():
        return VoteValidationResult(valid=False, text=text, reason="投票不能包含首尾空白")

    leak = check_word_leak(text, own_word)
    if leak is not None:
        return VoteValidationResult(valid=False, text=text, reason=leak)

    if len(text) > max_chars:
        return VoteValidationResult(
            valid=False,
            text=text,
            reason=f"投票超过 {max_chars} 字（当前 {len(text)} 字）",
        )

    valid_targets = {int(seat) for seat in allowed_seats if int(seat) != own_seat}

    if text == "我弃权":
        if not allow_abstain:
            return VoteValidationResult(valid=False, text=text, reason="PK 禁止弃权")
        return VoteValidationResult(valid=True, text="我弃权", abstain=True, target_seat=None)

    match = STRICT_VOTE_PATTERN.match(text)
    if match is None:
        return VoteValidationResult(
            valid=False,
            text=text,
            reason="投票格式必须严格为「我投N号」（阿拉伯数字）或「我弃权」",
        )

    target = int(match.group(1))
    if target == own_seat:
        return VoteValidationResult(valid=False, text=text, reason="不能投自己")
    if target not in valid_targets:
        return VoteValidationResult(
            valid=False,
            text=text,
            reason=f"{target}号不在本轮可投候选名单中",
        )
    return VoteValidationResult(
        valid=True,
        text=f"我投{target}号",
        abstain=False,
        target_seat=target,
    )


def format_vote_decision(
    *,
    abstain: bool,
    target_seat: int | None,
    own_seat: int,
    allowed_seats: Sequence[int],
    allow_abstain: bool = True,
    own_word: str = "",
) -> VoteValidationResult:
    """Convert structured Pydantic vote fields into a strict vote string and validate it."""
    if abstain:
        candidate = "我弃权"
    elif target_seat is None:
        return VoteValidationResult(
            valid=False,
            text="",
            reason="非弃权投票必须指定有效座位号 target_seat",
        )
    else:
        candidate = f"我投{target_seat}号"

    return parse_strict_vote(
        candidate,
        own_seat=own_seat,
        allowed_seats=allowed_seats,
        allow_abstain=allow_abstain,
        own_word=own_word,
    )


def fallback_vote(
    own_seat: int,
    allowed_seats: Sequence[int],
    *,
    allow_abstain: bool = True,
) -> str:
    """Return a guaranteed-legal fallback ballot when LLM retries are exhausted."""
    valid_targets = sorted({int(seat) for seat in allowed_seats if int(seat) != own_seat})
    if allow_abstain or not valid_targets:
        return "我弃权"
    return f"我投{valid_targets[0]}号"


def validate_eulogy(
    text: str,
    own_word: str,
    max_chars: int = EULOGY_MAX_CHARS,
) -> ValidationResult:
    """Strictly validate an eliminated player's public eulogy."""
    if not text or not text.strip():
        return ValidationResult(valid=False, text=text, reason="遗言不能为空")
    if "\n" in text or "\r" in text:
        return ValidationResult(valid=False, text=text, reason="遗言必须为单行")
    if text != text.strip():
        return ValidationResult(valid=False, text=text, reason="遗言不能包含首尾空白")

    leak = check_word_leak(text, own_word)
    if leak is not None:
        return ValidationResult(valid=False, text=text, reason=leak)

    for phrase in EULOGY_FORBIDDEN_PHRASES:
        if phrase in text:
            return ValidationResult(
                valid=False,
                text=text,
                reason=f"遗言不得包含自词比对或身份泄露句式「{phrase}」",
            )

    if len(text) > max_chars:
        return ValidationResult(
            valid=False,
            text=text,
            reason=f"遗言超过 {max_chars} 字（当前 {len(text)} 字）",
        )

    return ValidationResult(valid=True, text=text)


def validate_ready_ping(
    text: str,
    own_word: str,
    max_chars: int = READY_MAX_CHARS,
) -> ValidationResult:
    """Validate a ready-ping acknowledgment."""
    if not text or not text.strip():
        return ValidationResult(valid=False, text=text, reason="预备回复不能为空")
    if "\n" in text or "\r" in text:
        return ValidationResult(valid=False, text=text, reason="预备回复必须为单行")
    if text != text.strip():
        return ValidationResult(valid=False, text=text, reason="预备回复不能包含首尾空白")

    leak = check_word_leak(text, own_word)
    if leak is not None:
        return ValidationResult(valid=False, text=text, reason=leak)

    if len(text) > max_chars:
        return ValidationResult(
            valid=False,
            text=text,
            reason=f"预备回复超过 {max_chars} 字（当前 {len(text)} 字）",
        )

    return ValidationResult(valid=True, text=text)


def fallback_speech(own_word: str, max_chars: int = SPEECH_MAX_CHARS) -> str:
    """Return a guaranteed-valid, leak-free fallback speech within max_chars."""
    for candidate in _SAFE_SPEECH_FALLBACKS:
        clipped = candidate[:max_chars]
        if validate_speech(clipped, own_word, max_chars=max_chars).valid:
            return clipped
    return "这个东西挺常见的。"[:max_chars]


def fallback_eulogy(own_word: str, max_chars: int = EULOGY_MAX_CHARS) -> str:
    """Return a guaranteed-valid, leak-free fallback eulogy within max_chars."""
    for candidate in _SAFE_EULOGY_FALLBACKS:
        clipped = candidate[:max_chars]
        if validate_eulogy(clipped, own_word, max_chars=max_chars).valid:
            return clipped
    return "大家多核对前面几轮的细节。"[:max_chars]


def fallback_ready_ping(own_word: str, max_chars: int = READY_MAX_CHARS) -> str:
    """Return a guaranteed-valid, leak-free ready reply within max_chars."""
    for candidate in _SAFE_READY_FALLBACKS:
        clipped = candidate[:max_chars]
        if validate_ready_ping(clipped, own_word, max_chars=max_chars).valid:
            return clipped
    return "准备好了。"[:max_chars]
