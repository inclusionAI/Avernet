"""Persistence contract for Bot-team review notification delivery state."""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
        TodoBotTeamReviewNotificationClaimResult,
    )


@runtime_checkable
class TodoBotTeamReviewNotificationRepositoryProtocol(Protocol):
    @abstractmethod
    def claim_notification(
        self,
        notification_id: str,
        todo_id: str,
        stage_rollout_id: int,
        review_bot_id: str,
        now: datetime,
    ) -> TodoBotTeamReviewNotificationClaimResult:
        """Claim one stable notification target for delivery."""

        ...

    @abstractmethod
    def mark_sent(self, notification_id: str, now: datetime) -> None:
        """Record successful delivery and stop further claims."""

        ...

    @abstractmethod
    def mark_failed(self, notification_id: str, error: str, now: datetime) -> None:
        """Record a failed delivery attempt; the target may be claimed again."""

        ...


__all__ = ["TodoBotTeamReviewNotificationRepositoryProtocol"]
