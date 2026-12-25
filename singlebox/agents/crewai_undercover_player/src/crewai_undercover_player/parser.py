"""BCS message parsing and strict per-session context isolation for Undercover."""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any, Literal

from pydantic import BaseModel, Field

from crewai_undercover_player.rules import (
    EULOGY_MAX_CHARS,
    READY_MAX_CHARS,
    SPEECH_MAX_CHARS,
    VOTE_MAX_CHARS,
    VOTE_START_EXACT_TEXT,
)

_STATE_MACHINE_MARKER = "[State Machine Task]"
_NODE_ID_RE = re.compile(r"^node_id:\s*(.+)$", re.MULTILINE)
_DISPLAY_NAME_RE = re.compile(r"^display_name:\s*(.+)$", re.MULTILINE)
_SEAT_RE = re.compile(r"你是\s*(\d+)\s*号")
_WORD_RE = re.compile(r"(?:你的词是|词是)【([^】]+)】")
_ROUND_RE = re.compile(r"第\s*(\d+)\s*轮")
_MAX_CHARS_RE = re.compile(r"不超过\s*(\d+)\s*个?字")
_BLUNTNESS_RE = re.compile(r"本轮钝度\s*(\d+)")
_ALLOWED_LINE_RE = re.compile(r"可以投[：:]\s*([^\n；;。]+)")
_ROSTER_LINE_RE = re.compile(r"全场[：:]\s*([^\n。]+)")
_SEAT_NUMBER_RE = re.compile(r"(\d+)\s*号")
_UPSTREAM_HEADER_RE = re.compile(r"^\[([^\]]+)\]\s*$", re.MULTILINE)


class UpstreamSpeech(BaseModel):
    """A direct parent node artifact visible to the current collaboration node."""

    node_id: str
    content: str


class StateMachineEnvelope(BaseModel):
    """Parsed BCS [State Machine Task] envelope."""

    node_id: str
    display_name: str
    input_text: str
    upstream_outputs: list[UpstreamSpeech] = Field(default_factory=list)
    instruction: str


class SessionPlayerMemory(BaseModel):
    """Strictly per-session secret info (own seat and own word only)."""

    seat: int
    word: str


class SessionMemoryStore:
    """Bounded per-bcs_session_id store ensuring zero cross-game word leakage."""

    def __init__(self, max_sessions: int = 128) -> None:
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[str, SessionPlayerMemory] = OrderedDict()

    def remember(self, session_id: str, seat: int, word: str) -> None:
        cleaned_word = word.strip()
        if not session_id or not cleaned_word:
            return
        self._sessions[session_id] = SessionPlayerMemory(seat=seat, word=cleaned_word)
        self._sessions.move_to_end(session_id)
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)

    def get(self, session_id: str) -> SessionPlayerMemory | None:
        memory = self._sessions.get(session_id)
        if memory is not None:
            self._sessions.move_to_end(session_id)
        return memory

    def clear(self, session_id: str) -> None:
        self._sessions.pop(session_id, None)


class VoteStartTask(BaseModel):
    """Deterministic vote pre-confirmation node."""

    kind: Literal["vote_start"] = "vote_start"
    session_id: str
    node_id: str = "vote_start"
    exact_reply: str = VOTE_START_EXACT_TEXT


class SpeechTask(BaseModel):
    """Regular or PK speech turn containing only visible Input + direct Upstream Outputs."""

    kind: Literal["speech"] = "speech"
    session_id: str
    node_id: str
    seat: int
    word: str
    round_num: int
    is_pk: bool
    max_chars: int = SPEECH_MAX_CHARS
    bluntness: int = 4
    is_first_speaker: bool = False
    public_history: str = ""
    upstream_speeches: list[UpstreamSpeech] = Field(default_factory=list)
    instruction: str = ""


class VoteTask(BaseModel):
    """Regular or PK voting turn containing only visible Input + own word + allowed targets."""

    kind: Literal["vote"] = "vote"
    session_id: str
    node_id: str
    seat: int
    word: str
    round_num: int
    is_pk: bool
    allow_abstain: bool
    max_chars: int = VOTE_MAX_CHARS
    allowed_seats: list[int] = Field(default_factory=list)
    alive_roster: str = ""
    public_history: str = ""
    instruction: str = ""


class EulogyTask(BaseModel):
    """Public eulogy task delivered via bcs_assign_task after elimination."""

    kind: Literal["eulogy"] = "eulogy"
    session_id: str
    round_num: int
    max_chars: int = EULOGY_MAX_CHARS
    public_history: str = ""
    own_word: str = ""
    own_seat: int | None = None
    instruction: str = ""


class ReadyPingTask(BaseModel):
    """Short ready acknowledgment ping."""

    kind: Literal["ready_ping"] = "ready_ping"
    session_id: str
    max_chars: int = READY_MAX_CHARS
    own_word: str = ""
    instruction: str = ""


class OnboardNoticeTask(BaseModel):
    """Initial BCS onboarding prompt received by newly registered bots."""

    kind: Literal["onboard_notice"] = "onboard_notice"
    session_id: str
    raw_text: str


class FallbackTask(BaseModel):
    """Unexpected prompt fallback (never empty, obeys leak protection)."""

    kind: Literal["fallback"] = "fallback"
    session_id: str
    own_word: str = ""
    raw_text: str


ParsedTask = (
    VoteStartTask
    | SpeechTask
    | VoteTask
    | EulogyTask
    | ReadyPingTask
    | OnboardNoticeTask
    | FallbackTask
)


def extract_message_text(message: Any) -> str:
    """Extract plain text from BCS MessageContent (string or block array)."""
    if isinstance(message, str):
        return message
    if isinstance(message, dict):
        content = message.get("content", "")
        return extract_message_text(content)
    if isinstance(message, list):
        parts: list[str] = []
        for item in message:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
                elif isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return "\n".join(parts)
    return ""


def _parse_upstream_block(raw_block: str) -> list[UpstreamSpeech]:
    trimmed = raw_block.strip()
    if not trimmed or trimmed == "(none)":
        return []

    matches = list(_UPSTREAM_HEADER_RE.finditer(trimmed))
    if not matches:
        return [UpstreamSpeech(node_id="upstream", content=trimmed)]

    items: list[UpstreamSpeech] = []
    for index, match in enumerate(matches):
        node_id = match.group(1).strip()
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(trimmed)
        body = trimmed[start:end].strip()
        if body:
            items.append(UpstreamSpeech(node_id=node_id, content=body))
    return items


def parse_state_machine_envelope(raw_text: str) -> StateMachineEnvelope | None:
    """Parse a BCS [State Machine Task] block, discarding any outer group preamble."""
    marker_idx = raw_text.find(_STATE_MACHINE_MARKER)
    if marker_idx == -1:
        return None

    body = raw_text[marker_idx:]
    input_idx = body.find("\n[Input]\n")
    upstream_idx = body.find("\n[Upstream Outputs]")
    instruction_idx = body.find("\n[Instruction]\n")
    if input_idx == -1 or upstream_idx == -1 or instruction_idx == -1:
        return None
    if not (input_idx < upstream_idx < instruction_idx):
        return None

    header = body[:input_idx]
    node_match = _NODE_ID_RE.search(header)
    display_match = _DISPLAY_NAME_RE.search(header)
    if node_match is None:
        return None

    input_section = body[input_idx + len("\n[Input]\n") : upstream_idx].strip()
    # Strip optional fixed-loop metadata block if BCS inserts [Previous Iteration Result]
    loop_marker = input_section.find("\n[Previous Iteration Result]\n")
    if loop_marker != -1:
        input_section = input_section[:loop_marker].strip()

    upstream_section = body[upstream_idx + len("\n[Upstream Outputs]") : instruction_idx]
    instruction_section = body[instruction_idx + len("\n[Instruction]\n") :].strip()

    return StateMachineEnvelope(
        node_id=node_match.group(1).strip(),
        display_name=display_match.group(1).strip() if display_match else "",
        input_text=input_section,
        upstream_outputs=_parse_upstream_block(upstream_section),
        instruction=instruction_section,
    )


def _extract_int(pattern: re.Pattern[str], text: str, default: int) -> int:
    match = pattern.search(text)
    return int(match.group(1)) if match else default


def _parse_allowed_seats(instruction: str, own_seat: int) -> list[int]:
    match = _ALLOWED_LINE_RE.search(instruction)
    if match is None:
        return []
    seats: list[int] = []
    for num_match in _SEAT_NUMBER_RE.finditer(match.group(1)):
        seat_num = int(num_match.group(1))
        if seat_num != own_seat and seat_num not in seats:
            seats.append(seat_num)
    return seats


def _extract_eulogy_history(raw_text: str) -> str:
    marker = "到目前为止全场说过的话："
    start = raw_text.find(marker)
    if start == -1:
        return ""
    rest = raw_text[start + len(marker) :]
    end = rest.find("请说一句遗言")
    if end != -1:
        rest = rest[:end]
    return rest.strip()


def parse_task(
    session_id: str,
    raw_text: str,
    memory_store: SessionMemoryStore,
) -> ParsedTask:
    """Classify and parse an incoming chat.send prompt with strict context isolation."""
    lower = raw_text.lower()
    if "required to onboard" in lower or "use the bcs skill to onboard" in lower:
        return OnboardNoticeTask(session_id=session_id, raw_text=raw_text)

    envelope = parse_state_machine_envelope(raw_text)
    if envelope is not None:
        node_id = envelope.node_id
        instruction = envelope.instruction

        if node_id == "vote_start" or "【投票预备确认】" in instruction:
            return VoteStartTask(session_id=session_id, node_id=node_id)

        seat = _extract_int(_SEAT_RE, instruction, 0)
        word_match = _WORD_RE.search(instruction)
        word = word_match.group(1).strip() if word_match else ""
        if seat > 0 and word:
            memory_store.remember(session_id, seat=seat, word=word)

        round_num = _extract_int(_ROUND_RE, instruction, 1)

        if node_id.startswith("vote_") or ("可以投：" in instruction and "我投N号" in instruction):
            is_pk = "PK 投票" in instruction or "PK投票" in instruction or "禁止弃权" in instruction
            max_chars = _extract_int(_MAX_CHARS_RE, instruction, VOTE_MAX_CHARS)
            roster_match = _ROSTER_LINE_RE.search(instruction)
            allowed = _parse_allowed_seats(instruction, own_seat=seat)
            # Context isolation: explicitly ignore envelope.upstream_outputs (vote_start)
            return VoteTask(
                session_id=session_id,
                node_id=node_id,
                seat=seat,
                word=word,
                round_num=round_num,
                is_pk=is_pk,
                allow_abstain=not is_pk,
                max_chars=max_chars,
                allowed_seats=allowed,
                alive_roster=roster_match.group(1).strip() if roster_match else "",
                public_history=envelope.input_text,
                instruction=instruction,
            )

        if node_id.startswith("speak_") or ("描述你的词" in instruction and word):
            is_pk = "PK 发言" in instruction or "PK发言" in instruction or "本次 PK" in instruction
            max_chars = _extract_int(_MAX_CHARS_RE, instruction, SPEECH_MAX_CHARS)
            default_bluntness = {1: 4, 2: 3}.get(round_num, 2)
            bluntness = _extract_int(_BLUNTNESS_RE, instruction, default_bluntness)
            return SpeechTask(
                session_id=session_id,
                node_id=node_id,
                seat=seat,
                word=word,
                round_num=round_num,
                is_pk=is_pk,
                max_chars=max_chars,
                bluntness=bluntness,
                is_first_speaker="你是首发" in instruction,
                public_history=envelope.input_text,
                upstream_speeches=list(envelope.upstream_outputs),
                instruction=instruction,
            )

    if "【投票预备确认】" in raw_text:
        return VoteStartTask(session_id=session_id)

    session_memory = memory_store.get(session_id)
    known_word = session_memory.word if session_memory is not None else ""
    known_seat = session_memory.seat if session_memory is not None else None

    if "留一句遗言" in raw_text or "被投出局了" in raw_text:
        return EulogyTask(
            session_id=session_id,
            round_num=_extract_int(_ROUND_RE, raw_text, 1),
            max_chars=_extract_int(_MAX_CHARS_RE, raw_text, EULOGY_MAX_CHARS),
            public_history=_extract_eulogy_history(raw_text),
            own_word=known_word,
            own_seat=known_seat,
            instruction=raw_text.strip(),
        )

    if "表示你准备好了" in raw_text:
        return ReadyPingTask(
            session_id=session_id,
            max_chars=_extract_int(_MAX_CHARS_RE, raw_text, READY_MAX_CHARS),
            own_word=known_word,
            instruction=raw_text.strip(),
        )

    return FallbackTask(session_id=session_id, own_word=known_word, raw_text=raw_text.strip())
