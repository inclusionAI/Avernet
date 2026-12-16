"""Pluggable evaluation target runtime contracts shared across inline, Poolab, and BaaS eval_env backends."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from avernet_evolution.core.evolution_verify.rsi_gate import ComparisonReport

EvalRuntimeKind = Literal["inline_static", "external_poolab", "baas_eval_env"]


class UnsupportedEvalTargetError(ValueError):
    """Raised when a Bot or engine type is outside the target runtime's supported boundary."""


@dataclass(frozen=True)
class EvalCase:
    """One reproducible multi-turn evaluation case."""

    case_id: str
    turns: tuple[str, ...]
    expected_keywords: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CaseRolloutOutcome:
    """Recorded rollout transcript and independent score for one (revision, case)."""

    case_id: str
    revision_id: str
    session_id: str
    transcript: tuple[dict[str, str], ...]
    passed: bool
    score: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "revision_id": self.revision_id,
            "session_id": self.session_id,
            "transcript": [dict(m) for m in self.transcript],
            "passed": self.passed,
            "score": self.score,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CaseRolloutOutcome:
        return cls(
            case_id=str(data["case_id"]),
            revision_id=str(data["revision_id"]),
            session_id=str(data["session_id"]),
            transcript=tuple(dict(m) for m in (data.get("transcript") or ())),
            passed=bool(data["passed"]),
            score=float(data["score"]),
            error=data.get("error"),
        )


@dataclass(frozen=True)
class EvalTargetRequest:
    """Immutable evaluation request passed to any ``EvalTargetRuntimeProtocol`` implementation."""

    run_id: str
    bot_id: str
    owner_id: str
    actor_id: str
    bot_version: str
    bot_type: str
    engine_type: str
    parent_revision_id: str
    candidate_revision_id: str
    cases: tuple[EvalCase, ...]
    conditions_sha256: str
    baseline_id: str | None = None
    ttl_minutes: int = 720
    checkpoint_dir: Path | None = None
    seed: int = 0


@runtime_checkable
class EvalTargetRuntimeProtocol(Protocol):
    """Common evaluation target abstraction emitting canonical ``ComparisonReport`` for ``rsi_gate``."""

    kind: EvalRuntimeKind

    async def evaluate(self, request: EvalTargetRequest) -> ComparisonReport: ...
