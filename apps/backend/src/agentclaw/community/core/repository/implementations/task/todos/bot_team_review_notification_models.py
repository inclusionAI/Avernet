"""Tenant-scoped ORM model for Bot-team review notification state."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base
from agentclaw.community.core.task.todos.bot_team_review_notification_models import (
    MAX_BOT_TEAM_REVIEW_NOTIFICATION_ID_LENGTH,
    TodoBotTeamReviewNotificationRecord,
    TodoBotTeamReviewNotificationState,
)
from agentclaw.community.utils.avernet_tenant_guard import (
    register_avernet_tenant_guard,
)
from agentclaw.community.utils.env_utils import get_current_env

AutoIncrementBigInteger = BigInteger().with_variant(Integer, "sqlite")


class TodoBotTeamReviewNotificationModel(Base):
    """Persistent delivery state for one Bot-team review notification target."""

    __tablename__ = "ac_todo_bot_team_review_notification"

    id = Column(
        AutoIncrementBigInteger,
        primary_key=True,
        autoincrement=True,
        nullable=False,
    )
    notification_id = Column(
        String(MAX_BOT_TEAM_REVIEW_NOTIFICATION_ID_LENGTH), nullable=False
    )
    todo_id = Column(String(64), nullable=False)
    stage_rollout_id = Column(BigInteger, nullable=False)
    review_bot_id = Column(String(128), nullable=False)
    state = Column(String(32), nullable=False)
    attempt_count = Column(Integer, nullable=False, default=1)
    last_error = Column(Text, nullable=True)
    last_attempt_at = Column(DateTime, nullable=False, server_default=func.now())
    delivered_at = Column(DateTime, nullable=True)
    env = Column(String(20), nullable=False, default=get_current_env)
    avernet_tenant = Column(
        String(64),
        nullable=False,
        server_default="teamclaw",
    )
    gmt_create = Column(
        DateTime,
        nullable=False,
        server_default=func.now(),
    )
    gmt_modified = Column(
        DateTime,
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        UniqueConstraint(
            "avernet_tenant",
            "env",
            "notification_id",
            name="uk_todo_bot_team_review_notification_id",
        ),
        UniqueConstraint(
            "avernet_tenant",
            "env",
            "todo_id",
            "stage_rollout_id",
            "review_bot_id",
            name="uk_todo_bot_team_review_notification_target",
        ),
    )

    def to_record(self) -> TodoBotTeamReviewNotificationRecord:
        return TodoBotTeamReviewNotificationRecord(
            notification_id=self.notification_id,
            todo_id=self.todo_id,
            stage_rollout_id=self.stage_rollout_id,
            review_bot_id=self.review_bot_id,
            state=TodoBotTeamReviewNotificationState(self.state),
            attempt_count=self.attempt_count,
            last_error=self.last_error,
            last_attempt_at=self.last_attempt_at,
            delivered_at=self.delivered_at,
            created_at=self.gmt_create,
            updated_at=self.gmt_modified,
        )


register_avernet_tenant_guard(TodoBotTeamReviewNotificationModel)

__all__ = ["TodoBotTeamReviewNotificationModel"]
