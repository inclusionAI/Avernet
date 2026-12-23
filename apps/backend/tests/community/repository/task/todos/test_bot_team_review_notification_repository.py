from __future__ import annotations

from datetime import datetime

from agentclaw.community.core.repository.implementations.task.todos.bot_team_review_notification_repository import (
    TodoBotTeamReviewNotificationRepository,
)
from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
    TodoBotTeamReviewNotificationState,
    build_bot_team_review_notification_id,
)

NOW = datetime(2026, 12, 21, 8, 0)
LATER = datetime(2026, 12, 21, 8, 2)


def _claim(
    repository: TodoBotTeamReviewNotificationRepository,
    notification_id: str,
    *,
    now: datetime = NOW,
):
    return repository.claim_notification(
        notification_id,
        "todo_1",
        123,
        "bot_notify",
        now,
    )


def test_claim_creates_delivery_state_then_blocks_after_sent(db) -> None:
    repository = TodoBotTeamReviewNotificationRepository(db)
    notification_id = build_bot_team_review_notification_id(
        todo_id="todo_1",
        stage_rollout_id=123,
        review_bot_id="bot_notify",
    )

    first = _claim(repository, notification_id)
    repository.mark_sent(notification_id, LATER)
    second = _claim(repository, notification_id, now=LATER)

    assert first.claimed is True
    assert second.claimed is False
    assert first.record.state is TodoBotTeamReviewNotificationState.SENDING
    assert second.record.state is TodoBotTeamReviewNotificationState.SENT
    assert second.record.attempt_count == 1
    assert second.record.delivered_at == LATER


def test_failed_attempt_can_be_claimed_again_and_counts_attempts(db) -> None:
    repository = TodoBotTeamReviewNotificationRepository(db)
    notification_id = build_bot_team_review_notification_id(
        todo_id="todo_1",
        stage_rollout_id=123,
        review_bot_id="bot_notify",
    )

    first = _claim(repository, notification_id)
    repository.mark_failed(notification_id, "dispatch_failed", LATER)
    retry = _claim(repository, notification_id, now=LATER)

    assert first.claimed is True
    assert retry.claimed is True
    assert retry.record.state is TodoBotTeamReviewNotificationState.SENDING
    assert retry.record.attempt_count == 2
    assert retry.record.last_error == "dispatch_failed"
