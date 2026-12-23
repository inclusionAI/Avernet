"""Transactional persistence for Bot-team review notification state."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from injector import inject

from agentclaw.community.core.repository.implementations.task.todos.bot_team_review_notification_models import (
    TodoBotTeamReviewNotificationModel,
)
from agentclaw.community.core.repository.protocols.task.todo_bot_team_review_notifications import (
    TodoBotTeamReviewNotificationRepositoryProtocol,
)
from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
    TodoBotTeamReviewNotificationClaimResult,
    TodoBotTeamReviewNotificationState,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class TodoBotTeamReviewNotificationRepository(
    TodoBotTeamReviewNotificationRepositoryProtocol
):
    """Keep one delivery state row per Todo Bot-team review target."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    def _transaction(self) -> Any:
        transactional = getattr(self._db, "transactional_orm_session", None)
        return transactional() if transactional is not None else self._db.orm_session()

    @classmethod
    def _scoped_query(cls, db: Any, *, notification_id: str):
        return db.query(TodoBotTeamReviewNotificationModel).filter(
            TodoBotTeamReviewNotificationModel.env == get_current_env(),
            TodoBotTeamReviewNotificationModel.avernet_tenant
            == get_current_avernet_tenant(),
            TodoBotTeamReviewNotificationModel.notification_id == notification_id,
        )

    def claim_notification(
        self,
        notification_id: str,
        todo_id: str,
        stage_rollout_id: int,
        review_bot_id: str,
        now: datetime,
    ) -> TodoBotTeamReviewNotificationClaimResult:
        """Claim one stable notification target for a single delivery attempt."""

        with self._transaction() as db:
            row = (
                self._scoped_query(db, notification_id=notification_id)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                db.add(
                    TodoBotTeamReviewNotificationModel(
                        notification_id=notification_id,
                        todo_id=todo_id,
                        stage_rollout_id=stage_rollout_id,
                        review_bot_id=review_bot_id,
                        state=TodoBotTeamReviewNotificationState.SENDING.value,
                        attempt_count=1,
                        last_attempt_at=now,
                        env=get_current_env(),
                        avernet_tenant=get_current_avernet_tenant(),
                    )
                )
                db.flush()
                fresh = (
                    self._scoped_query(db, notification_id=notification_id)
                    .with_for_update()
                    .one()
                )
                return TodoBotTeamReviewNotificationClaimResult(
                    record=fresh.to_record(),
                    claimed=True,
                )

            if row.state == TodoBotTeamReviewNotificationState.SENT.value:
                return TodoBotTeamReviewNotificationClaimResult(
                    record=row.to_record(),
                    claimed=False,
                )

            row.state = TodoBotTeamReviewNotificationState.SENDING.value
            row.attempt_count += 1
            row.last_attempt_at = now
            db.flush()
            return TodoBotTeamReviewNotificationClaimResult(
                record=row.to_record(),
                claimed=True,
            )

    def mark_sent(self, notification_id: str, now: datetime) -> None:
        """Record successful delivery and stop further claims."""

        with self._transaction() as db:
            row = (
                self._scoped_query(db, notification_id=notification_id)
                .with_for_update()
                .one()
            )
            row.state = TodoBotTeamReviewNotificationState.SENT.value
            row.last_attempt_at = now
            row.delivered_at = now
            db.flush()

    def mark_failed(self, notification_id: str, error: str, now: datetime) -> None:
        """Record a failed attempt; the next scheduler tick may claim again."""

        with self._transaction() as db:
            row = (
                self._scoped_query(db, notification_id=notification_id)
                .with_for_update()
                .one()
            )
            row.state = TodoBotTeamReviewNotificationState.FAILED.value
            row.last_error = error
            row.last_attempt_at = now
            db.flush()


__all__ = ["TodoBotTeamReviewNotificationRepository"]
