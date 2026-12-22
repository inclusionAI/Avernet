"""Validate and record Todo product-level user-action events."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todo_user_action_events import (
    TodoUserActionEventRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_TODO_ID_LENGTH,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.user_action_event_models import (
    MAX_TODO_USER_ACTION_EVENT_ID_LENGTH,
    TodoUserActionEventAppendResult,
    TodoUserActionEventName,
    TodoUserActionEventRecord,
)
from agentclaw.community.core.task.todos.user_action_event_protocol import (
    TodoUserActionEventServiceProtocol,
)


BEIJING_TIMEZONE = ZoneInfo("Asia/Shanghai")
_REQUIRED_SPACE_EVENTS = frozenset(
    {
        TodoUserActionEventName.LIST_VIEW,
        TodoUserActionEventName.SEARCH,
        TodoUserActionEventName.CREATE_FROM_DIMA,
    }
)
_REQUIRED_TODO_EVENTS = frozenset(
    {
        TodoUserActionEventName.DETAIL_VIEW,
        TodoUserActionEventName.CREATE_MANUAL,
    }
)


class TodoUserActionEventService(TodoUserActionEventServiceProtocol):
    """Turn one verified product action into one append-only metrics event."""

    @inject
    def __init__(
        self,
        repository: TodoUserActionEventRepositoryProtocol,
        todos: TodoServiceProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._repository = repository
        self._todos = todos
        self._space_access = space_access

    async def record_event(
        self,
        *,
        event_id: str,
        event_name: TodoUserActionEventName | str,
        actor_id: str,
        space_id: int | None = None,
        todo_id: str | None = None,
    ) -> TodoUserActionEventAppendResult:
        normalized_event_id = self._required_text(
            event_id,
            "event_id",
            MAX_TODO_USER_ACTION_EVENT_ID_LENGTH,
        )
        try:
            normalized_event_name = TodoUserActionEventName(
                str(event_name).strip().lower()
            )
        except ValueError as error:
            raise ValidationError("unsupported todo user-action event_name") from error
        normalized_actor_id = self._required_text(
            actor_id,
            "actor_id",
            MAX_ACTOR_ID_LENGTH,
        )
        normalized_todo_id = self._optional_text(
            todo_id,
            "todo_id",
            MAX_TODO_ID_LENGTH,
        )
        space_id = self._optional_space_id(space_id)
        self._validate_targets(
            normalized_event_name,
            space_id=space_id,
            todo_id=normalized_todo_id,
        )

        if normalized_todo_id is not None:
            todo = await asyncio.to_thread(
                self._todos.get_todo,
                todo_id=normalized_todo_id,
                actor_id=normalized_actor_id,
            )
            if space_id is not None and space_id != todo.space_id:
                raise ValidationError("todo user-action space_id does not match todo_id")
            if normalized_event_name in _REQUIRED_SPACE_EVENTS:
                space_id = todo.space_id
        elif normalized_event_name in _REQUIRED_SPACE_EVENTS:
            await asyncio.to_thread(
                self._space_access.require_space_member,
                space_id=space_id,
                user_id=normalized_actor_id,
            )

        utc_now, beijing_now = _event_clock()
        event = TodoUserActionEventRecord(
            event_id=normalized_event_id,
            event_name=normalized_event_name,
            actor_id=normalized_actor_id,
            space_id=space_id,
            todo_id=normalized_todo_id,
            occurred_at=utc_now,
            stat_date=beijing_now.date(),
        )
        return await asyncio.to_thread(self._repository.append_event, event)

    @staticmethod
    def _required_text(value: str, field: str, max_length: int) -> str:
        if not isinstance(value, str):
            raise ValidationError(f"{field} must be a string")
        normalized = value.strip()
        if not normalized:
            raise ValidationError(f"{field} must not be empty")
        if len(normalized) > max_length:
            raise ValidationError(f"{field} is too long")
        return normalized

    @classmethod
    def _optional_text(cls, value: str | None, field: str, max_length: int) -> str | None:
        return None if value is None else cls._required_text(value, field, max_length)

    @staticmethod
    def _optional_space_id(value: int | None) -> int | None:
        if value is None:
            return None
        if type(value) is not int or value <= 0:
            raise ValidationError("space_id must be a positive integer")
        return value

    @staticmethod
    def _validate_targets(
        event_name: TodoUserActionEventName,
        *,
        space_id: int | None,
        todo_id: str | None,
    ) -> None:
        if event_name in _REQUIRED_SPACE_EVENTS and space_id is None:
            raise ValidationError(f"{event_name.value} requires space_id")
        if event_name in _REQUIRED_TODO_EVENTS and todo_id is None:
            raise ValidationError(f"{event_name.value} requires todo_id")
        if event_name is TodoUserActionEventName.CREATE_FROM_DIMA and todo_id is not None:
            raise ValidationError("dima import actions must not target one todo_id")


def _event_clock() -> tuple[datetime, datetime]:
    """Return the UTC instant and its Beijing wall-clock counterpart."""

    now = datetime.now(timezone.utc)
    return (now.replace(tzinfo=None), now.astimezone(BEIJING_TIMEZONE))
