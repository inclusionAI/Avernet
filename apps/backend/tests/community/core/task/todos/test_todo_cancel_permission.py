"""Cancellation authority: the Todo owner or a Space administrator."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError
from agentclaw.community.core.spaces.models import SpaceRole
from agentclaw.community.core.task.todos.errors import (
    TodoCancelForbiddenError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_stage_service import (
    TodoStageService,
)

NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def _todo(**overrides: Any) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Cancel me",
        "description": "Cancellation authority",
        "bot_id": "bot_1",
        "bot_name": "Bot One",
        "status": TodoStatus.IN_PROGRESS,
        "collab_context_id": None,
        "created_by": "creator_1",
        "created_at": NOW,
        "updated_at": NOW,
        "owner_id": "owner_1",
        "owner_name": "Owner One",
    }
    values.update(overrides)
    return TodoRecord(**values)


class _Todos:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo
        self.cancel_calls: list[dict[str, Any]] = []

    def get_todo(self, **_: Any) -> TodoRecord:
        return self.todo

    def cancel_todo(self, *, todo_id: str, reason: str | None = None) -> TodoRecord:
        self.cancel_calls.append({"todo_id": todo_id, "reason": reason})
        if self.todo.status in {TodoStatus.COMPLETED, TodoStatus.CANCELLED}:
            raise TodoStateConflictError(
                "Completed or cancelled Todos cannot be cancelled"
            )
        return _todo(status=TodoStatus.CANCELLED)


class _Spaces:
    def __init__(self, role: SpaceRole | None) -> None:
        self.role = role
        self.member_calls: list[dict[str, Any]] = []

    def require_space_member(self, **kwargs: Any):
        self.member_calls.append(kwargs)
        if self.role is None:
            raise SpaceAccessDeniedError("not a member")
        return SimpleNamespace(id=7), SimpleNamespace(
            user_id=kwargs["user_id"], user_name="Member Name"
        )

    def get_space_role(self, **_: Any):
        return self.role


def _service(todo: TodoRecord, role: SpaceRole | None):
    todos = _Todos(todo)
    spaces = _Spaces(role)
    service = TodoStageService(
        repository=todos,
        space_access=spaces,
        product_profiles=SimpleNamespace(),
        rollout_progress=SimpleNamespace(),
        cancellations=SimpleNamespace(),
    )
    return service, todos, spaces


def test_owner_can_cancel_own_todo() -> None:
    service, todos, _ = _service(_todo(owner_id="owner_1"), SpaceRole.MEMBER)

    result = service.cancel(todo_id="todo_1", actor_id="owner_1", reason="duplicate")

    assert result.status is TodoStatus.CANCELLED
    assert todos.cancel_calls == [{"todo_id": "todo_1", "reason": "duplicate"}]


@pytest.mark.parametrize(
    "role", [SpaceRole.ADMIN, SpaceRole.OWNER, SpaceRole.ADMINISTRATOR]
)
def test_space_administrator_can_cancel_someone_elses_todo(role: SpaceRole) -> None:
    service, todos, _ = _service(_todo(owner_id="owner_1"), role)

    result = service.cancel(todo_id="todo_1", actor_id="admin_1")

    assert result.status is TodoStatus.CANCELLED
    assert todos.cancel_calls == [{"todo_id": "todo_1", "reason": None}]


def test_creator_who_is_not_owner_is_forbidden() -> None:
    service, todos, _ = _service(
        _todo(created_by="creator_1", owner_id="owner_1"), SpaceRole.MEMBER
    )

    with pytest.raises(TodoCancelForbiddenError):
        service.cancel(todo_id="todo_1", actor_id="creator_1")

    assert todos.cancel_calls == []


def test_plain_member_is_forbidden() -> None:
    service, todos, _ = _service(_todo(owner_id="owner_1"), SpaceRole.MEMBER)

    with pytest.raises(TodoCancelForbiddenError):
        service.cancel(todo_id="todo_1", actor_id="someone_else")

    assert todos.cancel_calls == []


def test_non_member_cannot_cancel() -> None:
    service, todos, spaces = _service(_todo(owner_id="owner_1"), None)

    with pytest.raises(SpaceAccessDeniedError):
        service.cancel(todo_id="todo_1", actor_id="outsider")

    assert spaces.member_calls == [{"space_id": 7, "user_id": "outsider", "env": None}]
    assert todos.cancel_calls == []


@pytest.mark.parametrize("status", [TodoStatus.COMPLETED, TodoStatus.CANCELLED])
def test_terminal_todo_cancel_is_conflict_and_does_not_mutate(
    status: TodoStatus,
) -> None:
    service, todos, _ = _service(
        _todo(status=status, owner_id="owner_1"), SpaceRole.MEMBER
    )

    with pytest.raises(TodoStateConflictError):
        service.cancel(todo_id="todo_1", actor_id="owner_1")

    assert todos.cancel_calls == [{"todo_id": "todo_1", "reason": None}]
    assert todos.todo.status is status


def test_require_cancel_permission_returns_authorized_todo_without_mutating() -> None:
    service, todos, _ = _service(_todo(owner_id="owner_1"), SpaceRole.MEMBER)

    result = service.require_cancel_permission(todo_id="todo_1", actor_id="owner_1")

    assert result.todo_id == "todo_1"
    assert todos.cancel_calls == []


@pytest.mark.parametrize(
    ("status", "actor_id", "role", "expected"),
    [
        (TodoStatus.IN_PROGRESS, "owner_1", SpaceRole.MEMBER, True),
        (TodoStatus.IN_PROGRESS, "admin_1", SpaceRole.ADMIN, True),
        (TodoStatus.IN_PROGRESS, "member_1", SpaceRole.MEMBER, False),
        (TodoStatus.IN_PROGRESS, "outsider", None, False),
        (TodoStatus.COMPLETED, "owner_1", SpaceRole.MEMBER, False),
        (TodoStatus.CANCELLED, "owner_1", SpaceRole.MEMBER, False),
    ],
)
def test_can_cancel_projects_permission_and_terminal_state(
    status: TodoStatus,
    actor_id: str,
    role: SpaceRole | None,
    expected: bool,
) -> None:
    service, todos, _ = _service(_todo(status=status, owner_id="owner_1"), role)

    assert service.can_cancel(todo_id="todo_1", actor_id=actor_id) is expected
    assert todos.cancel_calls == []
