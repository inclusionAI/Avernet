"""Pure policy and bounded observations for long-running Stage recovery."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from ...errors import ContextCollabValidationError as Invalid

RECOVERY_SCAN_AGE = timedelta(hours=1)
INTERVENTION_FOLLOWUP_DELAY = timedelta(minutes=5)
INCONCLUSIVE_RECHECK_DELAY = timedelta(minutes=5)
MAX_INTERVENTION_ATTEMPTS = 3


class HealthVerdict(StrEnum):
    """A bounded interpretation of Stage and provider runtime evidence."""

    HEALTHY_PROGRESSING = "HEALTHY_PROGRESSING"
    LONG_RUNNING_VALID = "LONG_RUNNING_VALID"
    WAITING_EXTERNAL = "WAITING_EXTERNAL"
    STALLED_RECOVERABLE = "STALLED_RECOVERABLE"
    STALLED_NEEDS_REPLAN = "STALLED_NEEDS_REPLAN"
    SESSION_FINISHED_STAGE_RUNNING = "SESSION_FINISHED_STAGE_RUNNING"
    INCONCLUSIVE = "INCONCLUSIVE"


@dataclass(frozen=True)
class SessionCheckpoint:
    """Non-sensitive provider evidence persisted around an intervention."""

    run_id: str | None
    runtime_state: str | None
    last_event_seq: int | None
    message_digest: str
    work_message_count: int

    def __post_init__(self) -> None:
        if self.last_event_seq is not None and self.last_event_seq < 0:
            raise Invalid("session checkpoint sequence must be non-negative")
        if self.work_message_count < 0:
            raise Invalid("session checkpoint work count must be non-negative")
        if len(self.message_digest) > 128:
            raise Invalid("session checkpoint digest is too long")


FollowupDecision = Literal["recovered", "retry", "recheck", "block"]


def recovery_scan_due(now: datetime, state_entered_at: datetime) -> bool:
    """A running Stage is first eligible strictly after one hour."""

    if now.tzinfo is None or state_entered_at.tzinfo is None:
        raise Invalid("recovery clocks must be timezone-aware")
    return now - state_entered_at > RECOVERY_SCAN_AGE


def followup_due(now: datetime, sent_at: datetime) -> bool:
    """Every intervention receives a full five-minute observation period."""

    if now.tzinfo is None or sent_at.tzinfo is None:
        raise Invalid("followup clocks must be timezone-aware")
    return now - sent_at >= INTERVENTION_FOLLOWUP_DELAY


def shows_new_work(baseline: SessionCheckpoint, current: SessionCheckpoint) -> bool:
    """Require a new run with work, or same-run sequence plus message evidence.

    Provider acceptance, a successor rollout and a RUNNING state alone are not
    work evidence. Same-session digest-only changes are also insufficient because
    they may be the harness/planner acknowledgement itself.
    """

    if current.work_message_count <= 0:
        return False
    if current.run_id and current.run_id != baseline.run_id:
        return True
    if (
        baseline.last_event_seq is None
        or current.last_event_seq is None
        or current.last_event_seq <= baseline.last_event_seq
    ):
        return False
    return (
        current.message_digest != baseline.message_digest
        and current.work_message_count > baseline.work_message_count
    )


def followup_decision(attempt: int, verdict: HealthVerdict) -> FollowupDecision:
    """Choose the next durable action only after a due follow-up observation."""

    if type(attempt) is not int or not 1 <= attempt <= MAX_INTERVENTION_ATTEMPTS:
        raise Invalid("recovery attempt must be in 1..3")
    if verdict in {
        HealthVerdict.HEALTHY_PROGRESSING,
        HealthVerdict.LONG_RUNNING_VALID,
        HealthVerdict.WAITING_EXTERNAL,
    }:
        return "recovered"
    if verdict is HealthVerdict.INCONCLUSIVE:
        return "recheck"
    if attempt < MAX_INTERVENTION_ATTEMPTS:
        return "retry"
    return "block"
