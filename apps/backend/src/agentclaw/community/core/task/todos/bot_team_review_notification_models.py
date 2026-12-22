"""Stable local models for Bot-team review notification delivery state."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import NAMESPACE_URL, uuid5


MAX_BOT_TEAM_REVIEW_NOTIFICATION_ID_LENGTH = 128


class TodoBotTeamReviewNotificationState(StrEnum):
    """Delivery state of one stable Bot-team review notification target."""

    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"


@dataclass(frozen=True)
class TodoBotTeamReviewNotificationRecord:
    """One persisted notification target and its current delivery state."""

    notification_id: str
    todo_id: str
    stage_rollout_id: int
    review_bot_id: str
    state: TodoBotTeamReviewNotificationState
    attempt_count: int
    last_error: str | None
    last_attempt_at: datetime | None
    delivered_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TodoBotTeamReviewNotificationClaimResult:
    """Claim outcome for one stable notification target."""

    record: TodoBotTeamReviewNotificationRecord
    claimed: bool


def build_bot_team_review_notification_id(
    *,
    todo_id: str,
    stage_rollout_id: int,
    review_bot_id: str,
) -> str:
    """Build the stable target/message identity for one review notification."""

    return str(
        uuid5(
            NAMESPACE_URL,
            f"avernet-bot-team-review-notify:{todo_id}:"
            f"{stage_rollout_id}:{review_bot_id}",
        )
    )


__all__ = [
    "MAX_BOT_TEAM_REVIEW_NOTIFICATION_ID_LENGTH",
    "TodoBotTeamReviewNotificationClaimResult",
    "TodoBotTeamReviewNotificationRecord",
    "TodoBotTeamReviewNotificationState",
    "build_bot_team_review_notification_id",
]
