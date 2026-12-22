from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos.services.todo_usage_stats_service import (
    TodoUsageStatsService,
)
from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageDimension,
    TodoUsageEventRecord,
    TodoUsageEventWrite,
    TodoUsageQueryResult,
)


class FakeRepository:
    def __init__(self) -> None:
        self.events: list[TodoUsageEventWrite] = []

    def add_event(self, *, event: TodoUsageEventWrite) -> TodoUsageEventRecord:
        if event.client_event_id is not None:
            for existing in self.events:
                if existing.client_event_id == event.client_event_id:
                    return TodoUsageEventRecord(
                        event_id=existing.event_id,
                        action=existing.action,
                        space_id=existing.space_id,
                        user_id=existing.user_id,
                        event_date=existing.event_date,
                        todo_id=existing.todo_id,
                    )
        self.events.append(event)
        return TodoUsageEventRecord(
            event_id=event.event_id,
            action=event.action,
            space_id=event.space_id,
            user_id=event.user_id,
            event_date=event.event_date,
            todo_id=event.todo_id,
        )

    def aggregate(self, *, query) -> TodoUsageQueryResult:
        self.last_query = query
        return TodoUsageQueryResult(buckets=(), total_pv=0, total_uv=0)


class FakeSpaceAccess:
    def __init__(self, members: dict[int, set[str]] | None = None) -> None:
        self.members = members or {7: {"user_1", "user_2"}}

    def require_space_member(self, *, space_id: int, user_id: str, env=None):
        if user_id not in self.members.get(space_id, set()):
            raise ValidationError("not a space member")
        return object(), object()


def _service() -> tuple[TodoUsageStatsService, FakeRepository, FakeSpaceAccess]:
    repository = FakeRepository()
    space_access = FakeSpaceAccess()
    return TodoUsageStatsService(repository, space_access), repository, space_access


def test_record_event_uses_business_day_and_idempotency():
    service, repository, _ = _service()
    record = service.record_event(
        action=TodoUsageAction.LIST_VIEW,
        space_id=7,
        user_id="user_1",
        client_event_id="client_list_1",
        occurred_at=datetime(2026, 12, 21, 16, 30, tzinfo=timezone.utc),
    )
    assert record.event_date == date(2026, 12, 22)
    assert record.action is TodoUsageAction.LIST_VIEW
    assert record.user_id == "user_1"

    retry = service.record_event(
        action=TodoUsageAction.LIST_VIEW,
        space_id=7,
        user_id="user_1",
        client_event_id="client_list_1",
    )
    assert retry.event_id == record.event_id
    assert len(repository.events) == 1


def test_record_detail_requires_todo_id():
    service, _, _ = _service()
    with pytest.raises(ValidationError):
        service.record_event(
            action=TodoUsageAction.DETAIL_VIEW,
            space_id=7,
            user_id="user_1",
        )


def test_record_rejects_non_member_and_bad_client_event_id():
    service, repository, _ = _service()
    with pytest.raises(ValidationError):
        service.record_event(
            action=TodoUsageAction.LIST_VIEW,
            space_id=7,
            user_id="user_9",
        )
    with pytest.raises(ValidationError):
        service.record_event(
            action=TodoUsageAction.LIST_VIEW,
            space_id=7,
            user_id="user_1",
            client_event_id="bad id with spaces",
        )
    assert repository.events == []


def test_query_validates_span_and_space_membership():
    service, repository, _ = _service()
    with pytest.raises(ValidationError):
        service.query(
            actor_id="user_1",
            date_from=date(2026, 12, 22),
            date_to=date(2026, 12, 21),
        )
    with pytest.raises(ValidationError):
        service.query(
            actor_id="user_1",
            date_from=date(2025, 1, 1),
            date_to=date(2026, 12, 21),
        )
    with pytest.raises(ValidationError):
        service.query(actor_id="user_9", space_id=7)

    service.query(
        actor_id="user_1",
        date_from=date(2026, 12, 21),
        date_to=date(2026, 12, 21),
        dimensions=(TodoUsageDimension.DATE, TodoUsageDimension.ACTION),
        action=TodoUsageAction.SEARCH,
        space_id=7,
        todo_id=None,
    )
    query = repository.last_query
    assert query is not None
    assert query.date_from == date(2026, 12, 21)
    assert query.dimensions == (
        TodoUsageDimension.DATE,
        TodoUsageDimension.ACTION,
    )
    assert query.action is TodoUsageAction.SEARCH
    assert query.space_id == 7
