"""Idempotent append-only persistence for Todo user-action events."""

from __future__ import annotations

from injector import inject
from sqlalchemy.exc import IntegrityError

from agentclaw.community.core.repository.implementations.task.todos.user_action_event_models import (
    TodoUserActionEventModel,
)
from agentclaw.community.core.repository.protocols.task.todo_user_action_events import (
    TodoUserActionEventRepositoryProtocol,
)
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventAppendResult,
    TodoUserActionEventRecord,
)
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


class TodoUserActionEventRepository(TodoUserActionEventRepositoryProtocol):
    """Persist metric events with tenant-scoped event-id idempotency."""

    @inject
    def __init__(self, db: DatabasePlugin) -> None:
        self._db = db

    @classmethod
    def _event_query(cls, db, *, event_id: str):
        return (
            db.query(TodoUserActionEventModel)
            .filter(
                TodoUserActionEventModel.env == get_current_env(),
                TodoUserActionEventModel.avernet_tenant
                == get_current_avernet_tenant(),
                TodoUserActionEventModel.event_id == event_id,
            )
            .with_for_update()
        )

    def append_event(
        self, event: TodoUserActionEventRecord
    ) -> TodoUserActionEventAppendResult:
        with self._db.orm_session() as db:
            existing = self._event_query(db, event_id=event.event_id).one_or_none()
            if existing is not None:
                return TodoUserActionEventAppendResult(existing.to_event(), False)
            row = TodoUserActionEventModel(
                event_id=event.event_id,
                event_name=event.event_name.value,
                actor_id=event.actor_id,
                space_id=event.space_id,
                todo_id=event.todo_id,
                occurred_at=event.occurred_at,
                stat_date=event.stat_date,
                env=get_current_env(),
                avernet_tenant=get_current_avernet_tenant(),
            )
            db.add(row)
            nested = db.begin_nested()
            try:
                db.flush()
                nested.commit()
            except IntegrityError:
                nested.rollback()
                existing = self._event_query(
                    db, event_id=event.event_id
                ).one_or_none()
                if existing is None:
                    raise
                return TodoUserActionEventAppendResult(
                    existing.to_event(), created=False
                )
            return TodoUserActionEventAppendResult(event, created=True)
