"""Worker progress facts. Authentication/idempotency never come from the body."""

from __future__ import annotations
from dataclasses import asdict, dataclass
from datetime import datetime
import json
import re
from typing import TypeAlias
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_values import (
    positive_id,
    text,
    shape,
    MAX_CONTENT_BYTES,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)


@dataclass(frozen=True)
class ProgressEvent:
    type: EventTypeEnum
    stage_rollout_id: int
    artifacts: list[Artifact]
    acceptances: list[AcceptanceResult]
    error_msg: str

    def __post_init__(self) -> None:
        positive_id(self.stage_rollout_id)
        text(self.error_msg, empty=self.type is not EventTypeEnum.RUN_FAILED)
        if type(self.type) is not EventTypeEnum:
            raise Invalid("invalid ProgressEvent type")
        for values, cls in (
            (self.artifacts, Artifact),
            (self.acceptances, AcceptanceResult),
        ):
            if (
                type(values) is not list
                or len(values) > 100
                or any(type(v) is not cls for v in values)
            ):
                raise Invalid("invalid progress evidence")
        if self.type is EventTypeEnum.RUN_FINISHED and self.acceptances:
            raise Invalid("RUN_FINISHED must not contain acceptance results")
        if len(json.dumps(self.to_dict()).encode()) > MAX_CONTENT_BYTES:
            raise Invalid("progress evidence exceeds byte limit")

    def to_dict(self) -> dict:
        return {
            "type": self.type.value,
            "stage_rollout_id": self.stage_rollout_id,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "acceptances": [asdict(result) for result in self.acceptances],
            "error_msg": self.error_msg,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ProgressEvent:
        shape(
            data, {"type", "stage_rollout_id", "artifacts", "acceptances", "error_msg"}
        )
        if any(
            type(data[name]) is not list or len(data[name]) > 100
            for name in ("artifacts", "acceptances")
        ):
            raise Invalid("progress evidence must be bounded lists")
        try:
            kind = EventTypeEnum(data["type"])
            acceptances = []
            for item in data["acceptances"]:
                shape(item, {"condition", "passed", "reason"})
                acceptances.append(AcceptanceResult(**item))
            return cls(
                kind,
                data["stage_rollout_id"],
                [Artifact.from_dict(a) for a in data["artifacts"]],
                acceptances,
                data["error_msg"],
            )
        except (ValueError, TypeError):
            # Enum/constructor errors can embed caller-supplied inline values.
            raise Invalid("invalid progress event") from None


_CLARIFICATION_REF = re.compile(r"^evt_[0-9a-f]{32}$")
_CLARIFICATION_RESULTS = {"confirmed", "rejected", "timeout", "unclear"}


def _strict_text(value: object, name: str, *, maximum: int = 4096) -> str:
    if type(value) is not str:
        raise Invalid(f"{name} must be text")
    text(value, maximum=maximum)
    return value


def _aware_iso_time(value: object) -> str:
    value = _strict_text(value, "confirmed_at", maximum=64)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise Invalid("confirmed_at must be an ISO timestamp") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Invalid("confirmed_at must include a timezone")
    return value


@dataclass(frozen=True)
class ClarificationRequiredEvent:
    type: str
    stage_rollout_id: int
    todo_id: str
    question: str
    context: str

    def __post_init__(self) -> None:
        if self.type != "CLARIFICATION_REQUIRED":
            raise Invalid("invalid clarification required event")
        positive_id(self.stage_rollout_id)
        _strict_text(self.todo_id, "todo_id", maximum=128)
        _strict_text(self.question, "question")
        _strict_text(self.context, "context", maximum=16_384)
        if len(json.dumps(self.to_dict()).encode()) > MAX_CONTENT_BYTES:
            raise Invalid("clarification event exceeds byte limit")

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "stage_rollout_id": self.stage_rollout_id,
            "todo_id": self.todo_id,
            "question": self.question,
            "context": self.context,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ClarificationRequiredEvent":
        shape(data, {"type", "stage_rollout_id", "todo_id", "question", "context"})
        try:
            return cls(
                data["type"],
                data["stage_rollout_id"],
                data["todo_id"],
                data["question"],
                data["context"],
            )
        except (KeyError, TypeError, ValueError):
            raise Invalid("invalid clarification required event") from None


@dataclass(frozen=True)
class ClarificationResultEvent:
    type: str
    stage_rollout_id: int
    clarification_ref: str
    result: str
    conclusion: str
    participants: list[str]
    confirmed_at: str

    def __post_init__(self) -> None:
        if self.type != "CLARIFICATION_RESULT":
            raise Invalid("invalid clarification result event")
        positive_id(self.stage_rollout_id)
        if type(self.clarification_ref) is not str or not _CLARIFICATION_REF.fullmatch(
            self.clarification_ref
        ):
            raise Invalid("invalid clarification_ref")
        if type(self.result) is not str or self.result not in _CLARIFICATION_RESULTS:
            raise Invalid("invalid clarification result")
        _strict_text(self.conclusion, "conclusion", maximum=16_384)
        if (
            type(self.participants) is not list
            or len(self.participants) > 100
            or any(type(value) is not str for value in self.participants)
        ):
            raise Invalid("participants must be a bounded text list")
        for participant in self.participants:
            _strict_text(participant, "participant", maximum=128)
        if len(set(self.participants)) != len(self.participants):
            raise Invalid("participants must be unique")
        _aware_iso_time(self.confirmed_at)
        if len(json.dumps(self.to_dict()).encode()) > MAX_CONTENT_BYTES:
            raise Invalid("clarification event exceeds byte limit")

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "stage_rollout_id": self.stage_rollout_id,
            "clarification_ref": self.clarification_ref,
            "result": self.result,
            "conclusion": self.conclusion,
            "participants": list(self.participants),
            "confirmed_at": self.confirmed_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ClarificationResultEvent":
        shape(
            data,
            {
                "type",
                "stage_rollout_id",
                "clarification_ref",
                "result",
                "conclusion",
                "participants",
                "confirmed_at",
            },
        )
        try:
            return cls(
                data["type"],
                data["stage_rollout_id"],
                data["clarification_ref"],
                data["result"],
                data["conclusion"],
                data["participants"],
                data["confirmed_at"],
            )
        except (KeyError, TypeError, ValueError):
            raise Invalid("invalid clarification result event") from None


RolloutEvent: TypeAlias = (
    ProgressEvent | ClarificationRequiredEvent | ClarificationResultEvent
)


def parse_rollout_event(data: dict) -> RolloutEvent:
    if type(data) is not dict:
        raise Invalid("invalid rollout event")
    event_type = data.get("type")
    if event_type == "CLARIFICATION_REQUIRED":
        return ClarificationRequiredEvent.from_dict(data)
    if event_type == "CLARIFICATION_RESULT":
        return ClarificationResultEvent.from_dict(data)
    if event_type in {value.value for value in EventTypeEnum}:
        return ProgressEvent.from_dict(data)
    raise Invalid("invalid rollout event")
