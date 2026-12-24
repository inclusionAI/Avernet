from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentclaw.community.core.task.todos.follower_models import (
    TodoFollowerOrigin,
    TodoFollowerRecord,
    TodoFollowerStatus,
)
from agentclaw.community.core.task.todos.models import TodoPage, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_follower_service import (
    TodoFollowerService,
)

_NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


def _todo(*, owner_id: str = "owner_1") -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="Follow me",
        description="body",
        bot_id="bot_1",
        bot_name="Bot One",
        status=TodoStatus.IN_PROGRESS,
        collab_context_id=None,
        created_by="creator_1",
        created_at=_NOW,
        updated_at=_NOW,
        owner_id=owner_id,
        owner_name=owner_id,
    )


class _Todos:
    def __init__(
        self, *, todo: TodoRecord | None = None, error: Exception | None = None
    ) -> None:
        self.todo = todo or _todo()
        self.error = error
        self.get_calls: list[dict[str, object]] = []
        self.list_calls: list[dict[str, object]] = []

    def get_todo(self, **kwargs: object) -> TodoRecord:
        self.get_calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.todo

    def list_todos(self, **kwargs: object) -> TodoPage:
        self.list_calls.append(kwargs)
        return TodoPage(total=1, items=(self.todo,))


class _Followers:
    def __init__(self, *, following: bool = False) -> None:
        self.following = following
        self.follow_calls: list[dict[str, object]] = []
        self.unfollow_calls: list[dict[str, object]] = []
        self.records: tuple[TodoFollowerRecord, ...] = ()

    def follow(self, **kwargs: object) -> object:
        self.follow_calls.append(kwargs)
        self.following = True
        return _record()

    def unfollow(self, **kwargs: object) -> object:
        self.unfollow_calls.append(kwargs)
        self.following = False
        return _record(status=TodoFollowerStatus.CANCELED)

    def is_following(self, **kwargs: object) -> bool:
        return self.following

    def count_active_followers(self, **kwargs: object) -> int:
        return 1 if self.following else 0

    def list_active_followers(self, **kwargs: object) -> tuple[TodoFollowerRecord, ...]:
        return self.records


def _record(
    status: TodoFollowerStatus = TodoFollowerStatus.ACTIVE,
) -> TodoFollowerRecord:
    return TodoFollowerRecord(
        todo_id="todo_1",
        user_id="user_1",
        user_name_snapshot="User One",
        origin=TodoFollowerOrigin.MANUAL,
        status=status,
        created_by="user_1",
        created_at=_NOW,
        updated_at=_NOW,
    )


def test_follow_uses_actor_and_reports_owner_state() -> None:
    todos = _Todos(todo=_todo(owner_id="user_1"))
    followers = _Followers()
    service = TodoFollowerService(followers=followers, todos=todos)

    state = service.follow_todo(
        todo_id="todo_1", actor_id="user_1", actor_name=" User One "
    )

    assert followers.follow_calls == [
        {
            "todo_id": "todo_1",
            "user_id": "user_1",
            "user_name_snapshot": "User One",
            "origin": TodoFollowerOrigin.MANUAL,
            "created_by": "user_1",
        }
    ]
    assert state.is_following is True
    assert state.is_owner is True
    assert state.is_related is True
    assert state.follower_count == 1


def test_follow_denied_by_space_check_never_writes_follower() -> None:
    todos = _Todos(error=PermissionError("not a member"))
    followers = _Followers()
    service = TodoFollowerService(followers=followers, todos=todos)

    with pytest.raises(PermissionError):
        service.follow_todo(todo_id="todo_1", actor_id="stranger")

    assert followers.follow_calls == []


def test_list_related_todos_passes_related_user_id_not_owner_semantics() -> None:
    todos = _Todos()
    service = TodoFollowerService(followers=_Followers(), todos=todos)

    service.list_related_todos(
        space_id=7,
        actor_id="actor_1",
        related_user_id="user_1",
        keyword=None,
        status=None,
        bot_id=None,
        template_id=None,
        page=1,
        page_size=10,
    )

    call = todos.list_calls[0]
    assert call["related_user_id"] == "user_1"
    assert call["owner_id"] is None
    assert call["follower_user_id"] is None
