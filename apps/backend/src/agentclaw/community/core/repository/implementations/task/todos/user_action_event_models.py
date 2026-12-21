"""Tenant-scoped ORM model for Todo user-action metrics events."""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Date,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventName,
    TodoUserActionEventRecord,
)
from agentclaw.community.utils.avernet_tenant_guard import register_avernet_tenant_guard
from agentclaw.community.utils.env_utils import get_current_env

AutoIncrementBigInteger = BigInteger().with_variant(Integer, "sqlite")


class TodoUserActionEventModel(Base):
    """One append-only product action used for daily PV/UV aggregation."""

    __tablename__ = "ac_todo_user_action_event"

    id = Column(
        AutoIncrementBigInteger,
        primary_key=True,
        autoincrement=True,
        nullable=False,
    )
    event_id = Column(String(128), nullable=False)
    event_name = Column(String(64), nullable=False)
    actor_id = Column(String(256), nullable=False)
    space_id = Column(BigInteger, nullable=True)
    todo_id = Column(String(64), nullable=True)
    occurred_at = Column(DateTime, nullable=False)
    stat_date = Column(Date, nullable=False)
    env = Column(String(20), nullable=False, default=get_current_env)
    avernet_tenant = Column(String(64), nullable=False, server_default="teamclaw")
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
            "event_id",
            name="uk_todo_user_action_event_tenant_env_id",
        ),
        Index(
            "idx_todo_user_action_event_daily",
            "avernet_tenant",
            "env",
            "event_name",
            "stat_date",
        ),
        Index(
            "idx_todo_user_action_event_todo",
            "avernet_tenant",
            "env",
            "todo_id",
            "stat_date",
        ),
        Index(
            "idx_todo_user_action_event_space",
            "avernet_tenant",
            "env",
            "space_id",
            "event_name",
            "stat_date",
        ),
    )

    def to_event(self) -> TodoUserActionEventRecord:
        return TodoUserActionEventRecord(
            event_id=self.event_id,
            event_name=TodoUserActionEventName(self.event_name),
            actor_id=self.actor_id,
            space_id=self.space_id,
            todo_id=self.todo_id,
            occurred_at=self.occurred_at,
            stat_date=self.stat_date,
        )


register_avernet_tenant_guard(TodoUserActionEventModel)

__all__ = ["TodoUserActionEventModel"]
