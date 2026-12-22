"""Policy for explicit user-initiated Todo usage PV/UV statistics."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, timezone

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todo_usage_stats import (
    TodoUsageStatsRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.usage_stats_models import (
    BUSINESS_TIMEZONE,
    MAX_USAGE_CLIENT_EVENT_ID_LENGTH,
    MAX_USAGE_QUERY_SPAN_DAYS,
    MAX_USAGE_TODO_ID_LENGTH,
    MAX_USAGE_USER_ID_LENGTH,
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageEventWrite,
    TodoUsageQuery,
    TodoUsageQueryResult,
    business_today,
    canonicalize_usage_dimensions,
)
from agentclaw.community.core.task.todos.usage_stats_service_protocol import (
    TodoUsageStatsServiceProtocol,
)


_CLIENT_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,%d}$" % MAX_USAGE_CLIENT_EVENT_ID_LENGTH)


class TodoUsageStatsService(TodoUsageStatsServiceProtocol):
    """Validate caller intent, then append or aggregate usage facts."""

    @inject
    def __init__(
        self,
        repository: TodoUsageStatsRepositoryProtocol,
        space_access: SpaceAccessServiceProtocol,
    ) -> None:
        self._repository = repository
        self._space_access = space_access

    def record_event(
        self,
        *,
        action: TodoUsageAction,
        space_id: int,
        user_id: str,
        todo_id: str | None = None,
        client_event_id: str | None = None,
        occurred_at: datetime | None = None,
    ) -> TodoUsageEventRecord:
        action = TodoUsageAction(action)
        actor_id = self._require_user_id(user_id)
        if not isinstance(space_id, int) or isinstance(space_id, bool) or space_id <= 0:
            raise ValidationError("space_id must be a positive integer")
        normalized_todo_id = self._normalize_todo_id(todo_id)
        if action is TodoUsageAction.DETAIL_VIEW and normalized_todo_id is None:
            raise ValidationError("todo_id is required for detail_view usage events")
        normalized_client_event_id = self._normalize_client_event_id(client_event_id)

        # A verified Human can only report usage for a Space they belong to.
        # This is what keeps arbitrary API callers from inflating product stats.
        self._space_access.require_space_member(space_id=space_id, user_id=actor_id)

        event_date = self._event_date(occurred_at)
        event = TodoUsageEventWrite(
            event_id=f"todouse_{uuid.uuid4().hex}",
            action=action,
            space_id=space_id,
            user_id=actor_id,
            event_date=event_date,
            todo_id=normalized_todo_id,
            client_event_id=normalized_client_event_id,
        )
        return self._repository.add_event(event=event)

    def query(
        self,
        *,
        actor_id: str,
        date_from: date | None = None,
        date_to: date | None = None,
        dimensions: tuple[TodoUsageDimension, ...] = (),
        action: TodoUsageAction | None = None,
        space_id: int | None = None,
        todo_id: str | None = None,
    ) -> TodoUsageQueryResult:
        actor = self._require_user_id(actor_id)
        today = business_today()
        start = date_from or today
        end = date_to or today
        if start > end:
            raise ValidationError("date_from must be on or before date_to")
        if (end - start).days > MAX_USAGE_QUERY_SPAN_DAYS:
            raise ValidationError(
                f"usage query span must be at most {MAX_USAGE_QUERY_SPAN_DAYS} days"
            )
        normalized_dimensions = canonicalize_usage_dimensions(
            tuple(TodoUsageDimension(dimension) for dimension in dimensions)
        )
        normalized_action = TodoUsageAction(action) if action is not None else None
        normalized_todo_id = self._normalize_todo_id(todo_id)
        if space_id is not None:
            if space_id <= 0:
                raise ValidationError("space_id must be a positive integer")
            self._space_access.require_space_member(space_id=space_id, user_id=actor)
        return self._repository.aggregate(
            query=TodoUsageQuery(
                date_from=start,
                date_to=end,
                dimensions=normalized_dimensions,
                action=normalized_action,
                space_id=space_id,
                todo_id=normalized_todo_id,
            )
        )

    @classmethod
    def _event_date(cls, occurred_at: datetime | None) -> date:
        moment = occurred_at or datetime.now(timezone.utc)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(BUSINESS_TIMEZONE).date()

    @staticmethod
    def _require_user_id(value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError("user_id is required")
        user_id = value.strip()
        if len(user_id) > MAX_USAGE_USER_ID_LENGTH:
            raise ValidationError("user_id is too long")
        return user_id

    @staticmethod
    def _normalize_todo_id(todo_id: str | None) -> str | None:
        if todo_id is None:
            return None
        if not isinstance(todo_id, str):
            raise ValidationError("todo_id must be a string")
        normalized = todo_id.strip()
        if not normalized:
            return None
        if len(normalized) > MAX_USAGE_TODO_ID_LENGTH:
            raise ValidationError("todo_id is too long")
        return normalized

    @staticmethod
    def _normalize_client_event_id(client_event_id: str | None) -> str | None:
        if client_event_id is None:
            return None
        if not isinstance(client_event_id, str):
            raise ValidationError("client_event_id must be a string")
        normalized = client_event_id.strip()
        if not normalized:
            return None
        if not _CLIENT_EVENT_ID_RE.fullmatch(normalized):
            raise ValidationError("client_event_id contains unsupported characters")
        return normalized


__all__ = ["TodoUsageStatsService"]
