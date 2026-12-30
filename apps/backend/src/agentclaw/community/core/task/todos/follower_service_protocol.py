"""Product contract for Todo follower actions and list projections."""

from __future__ import annotations

from abc import abstractmethod
from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.todos.follower_models import (
    TodoFollowerRecord,
    TodoFollowerState,
)
from agentclaw.community.core.task.todos.models import TodoPage


@runtime_checkable
class TodoFollowerServiceProtocol(Protocol):
    """Follower operations that never bypass Space permission checks."""

    @abstractmethod
    def follow_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str | None = None,
        env: str | None = None,
    ) -> TodoFollowerState: ...

    @abstractmethod
    def unfollow_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoFollowerState: ...

    @abstractmethod
    def get_follower_state(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> TodoFollowerState: ...

    @abstractmethod
    def list_followers(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> tuple[TodoFollowerRecord, ...]: ...

    @abstractmethod
    def list_followed_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        keyword: str | None,
        status: str | None,
        bot_id: str | None,
        template_id: str | None,
        page: int,
        page_size: int,
        env: str | None = None,
    ) -> TodoPage: ...

    @abstractmethod
    def list_related_todos(
        self,
        *,
        space_id: int,
        actor_id: str,
        related_user_id: str,
        keyword: str | None,
        status: str | None,
        bot_id: str | None,
        template_id: str | None,
        page: int,
        page_size: int,
        env: str | None = None,
    ) -> TodoPage: ...


__all__ = ["TodoFollowerServiceProtocol"]
