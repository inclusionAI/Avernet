from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.task.todos import services
from agentclaw.community.core.task.todos.services.todo_user_action_event_service import (
    TodoUserActionEventService,
)
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventAppendResult,
    TodoUserActionEventRecord,
)


NOW = datetime(2026, 12, 21, 16, 17, tzinfo=timezone.utc)


@dataclass
class _Repository:
    rows: dict[str, TodoUserActionEventRecord] = field(default_factory=dict)

    def append_event(self, event):
        existing = self.rows.get(event.event_id)
        if existing is not None:
            return TodoUserActionEventAppendResult(existing, False)
        self.rows[event.event_id] = event
        return TodoUserActionEventAppendResult(event, True)


@dataclass
class _TodoService:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def get_todo(self, *, todo_id: str, actor_id: str):
        self.calls.append({"todo_id": todo_id, "actor_id": actor_id})
        return type("Todo", (), {"space_id": 7})()


@dataclass
class _SpaceAccess:
    calls: list[dict[str, Any]] = field(default_factory=list)

    def require_space_member(self, *, space_id: int, user_id: str):
        self.calls.append({"space_id": space_id, "user_id": user_id})
        return None


def _service(monkeypatch, *, clock=NOW):
    repository = _Repository()
    todos = _TodoService()
    spaces = _SpaceAccess()
    monkeypatch.setattr(
        services.todo_user_action_event_service,
        "_event_clock",
        lambda: (
            clock.replace(tzinfo=None),
            clock.astimezone(timezone(timedelta(hours=8), name="Asia/Shanghai")),
        ),
    )
    return TodoUserActionEventService(repository, todos, spaces), repository, todos, spaces


@pytest.mark.asyncio
async def test_list_view_requires_space_membership(monkeypatch) -> None:
    service, repository, _todos, spaces = _service(monkeypatch)

    result = await service.record_event(
        event_id="evt_list",
        event_name="todo_list_view",
        actor_id="149844",
        space_id=7,
    )

    assert result.created is True
    assert spaces.calls == [{"space_id": 7, "user_id": "149844"}]
    assert repository.rows["evt_list"].space_id == 7


@pytest.mark.asyncio
async def test_detail_view_uses_todo_access_and_beijing_stat_date(monkeypatch) -> None:
    service, repository, todos, spaces = _service(
        monkeypatch,
        clock=datetime(2026, 12, 21, 16, 17, tzinfo=timezone.utc),
    )

    await service.record_event(
        event_id="evt_detail",
        event_name="todo_detail_view",
        actor_id="149844",
        space_id=7,
        todo_id="todo_1",
    )

    assert todos.calls == [{"todo_id": "todo_1", "actor_id": "149844"}]
    assert spaces.calls == []
    assert repository.rows["evt_detail"].space_id == 7
    assert repository.rows["evt_detail"].todo_id == "todo_1"
    # 2026-12-21 16:17 UTC is 2026-12-22 Beijing time.
    assert repository.rows["evt_detail"].stat_date.isoformat() == "2026-12-22"


@pytest.mark.asyncio
async def test_rejects_unsupported_name_and_missing_references(monkeypatch) -> None:
    service, _repository, _todos, _spaces = _service(monkeypatch)

    with pytest.raises(ValidationError):
        await service.record_event(
            event_id="evt_bad",
            event_name="todo_run",
            actor_id="149844",
            space_id=7,
        )
    with pytest.raises(ValidationError):
        await service.record_event(
            event_id="evt_missing_space",
            event_name="todo_list_view",
            actor_id="149844",
        )
    with pytest.raises(ValidationError):
        await service.record_event(
            event_id="evt_missing_todo",
            event_name="todo_detail_view",
            actor_id="149844",
        )
    with pytest.raises(ValidationError):
        await service.record_event(
            event_id="evt_dima",
            event_name="todo_create_from_dima",
            actor_id="149844",
            space_id=7,
            todo_id="todo_batch",
        )


@pytest.mark.asyncio
async def test_repository_failure_is_not_swallowed(monkeypatch) -> None:
    class _FailingRepository:
        def append_event(self, event):
            raise RuntimeError("database unavailable")

    spaces = _SpaceAccess()
    service = TodoUserActionEventService(_FailingRepository(), _TodoService(), spaces)

    with pytest.raises(RuntimeError, match="database unavailable"):
        await service.record_event(
            event_id="evt_fail",
            event_name="todo_search",
            actor_id="149844",
            space_id=7,
        )
