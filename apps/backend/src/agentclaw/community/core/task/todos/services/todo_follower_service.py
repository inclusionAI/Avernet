"""Product policy for Todo follow/unfollow and related list projections."""

from __future__ import annotations

from injector import inject

from agentclaw.community.core.errors import ValidationError
from agentclaw.community.core.repository.protocols.task.todo_followers import (
    TodoFollowerRepositoryProtocol,
)
from agentclaw.community.core.task.todos.follower_models import (
    MAX_FOLLOWER_USER_NAME_LENGTH,
    TodoFollowerOrigin,
    TodoFollowerRecord,
    TodoFollowerState,
)
from agentclaw.community.core.task.todos.follower_service_protocol import (
    TodoFollowerServiceProtocol,
)
from agentclaw.community.core.task.todos.models import (
    MAX_ACTOR_ID_LENGTH,
    MAX_TODO_ID_LENGTH,
    TodoPage,
    TodoRecord,
)
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol

_MANUAL_ORIGIN = TodoFollowerOrigin.MANUAL


class TodoFollowerService(TodoFollowerServiceProtocol):
    """Read/write followers after the caller's Space access is established."""

    @inject
    def __init__(
        self,
        *,
        followers: TodoFollowerRepositoryProtocol,
        todos: TodoServiceProtocol,
    ) -> None:
        self._followers = followers
        self._todos = todos

    def follow_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str | None = None,
        env: str | None = None,
    ) -> TodoFollowerState:
        todo, normalized_actor_id, user_name = self._load_todo(
            todo_id=todo_id,
            actor_id=actor_id,
            actor_name=actor_name,
            env=env,
        )
        self._followers.follow(
            todo_id=todo.todo_id,
            user_id=normalized_actor_id,
            user_name_snapshot=user_name,
            origin=_MANUAL_ORIGIN,
            created_by=normalized_actor_id,
        )
        return self._state(todo=todo, actor_id=normalized_actor_id)

    def unfollow_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoFollowerState:
        todo, normalized_actor_id, _name = self._load_todo(
            todo_id=todo_id,
            actor_id=actor_id,
            actor_name=None,
            env=env,
        )
        self._followers.unfollow(
            todo_id=todo.todo_id,
            user_id=normalized_actor_id,
        )
        return self._state(todo=todo, actor_id=normalized_actor_id)

    def get_follower_state(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> TodoFollowerState:
        todo, normalized_actor_id, _name = self._load_todo(
            todo_id=todo_id,
            actor_id=actor_id,
            actor_name=None,
            env=env,
        )
        return self._state(todo=todo, actor_id=normalized_actor_id)

    def list_followers(
        self, *, todo_id: str, actor_id: str, env: str | None = None
    ) -> tuple[TodoFollowerRecord, ...]:
        todo, _normalized_actor_id, _name = self._load_todo(
            todo_id=todo_id,
            actor_id=actor_id,
            actor_name=None,
            env=env,
        )
        return self._followers.list_active_followers(todo_id=todo.todo_id)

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
    ) -> TodoPage:
        return self._todos.list_todos(
            space_id=space_id,
            actor_id=actor_id,
            keyword=keyword,
            status=status,
            bot_id=bot_id,
            template_id=template_id,
            owner_id=None,
            related_user_id=None,
            follower_user_id=actor_id,
            page=page,
            page_size=page_size,
            env=env,
        )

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
    ) -> TodoPage:
        return self._todos.list_todos(
            space_id=space_id,
            actor_id=actor_id,
            keyword=keyword,
            status=status,
            bot_id=bot_id,
            template_id=template_id,
            owner_id=None,
            related_user_id=related_user_id,
            follower_user_id=None,
            page=page,
            page_size=page_size,
            env=env,
        )

    def _load_todo(
        self,
        *,
        todo_id: str,
        actor_id: str,
        actor_name: str | None,
        env: str | None,
    ) -> tuple[TodoRecord, str, str]:
        normalized_todo_id = self._required_text(todo_id, "todo_id", MAX_TODO_ID_LENGTH)
        normalized_actor_id = self._required_text(
            actor_id, "actor_id", MAX_ACTOR_ID_LENGTH
        )
        todo = self._todos.get_todo(
            todo_id=normalized_todo_id, actor_id=normalized_actor_id, env=env
        )
        if actor_name is None:
            user_name = normalized_actor_id
        elif not isinstance(actor_name, str):
            raise ValidationError("actor_name must be a string")
        else:
            user_name = actor_name.strip()[:MAX_FOLLOWER_USER_NAME_LENGTH]
            if not user_name:
                user_name = normalized_actor_id
        return todo, normalized_actor_id, user_name

    def _state(self, *, todo: TodoRecord, actor_id: str) -> TodoFollowerState:
        is_following = self._followers.is_following(
            todo_id=todo.todo_id, user_id=actor_id
        )
        is_owner = bool(todo.owner_id) and todo.owner_id == actor_id
        return TodoFollowerState(
            todo_id=todo.todo_id,
            user_id=actor_id,
            is_following=is_following,
            is_owner=is_owner,
            is_related=is_following or is_owner,
            follower_count=self._followers.count_active_followers(todo_id=todo.todo_id),
        )

    @staticmethod
    def _required_text(value: object, field: str, max_length: int) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{field} must be a non-empty string")
        text = value.strip()
        if len(text) > max_length:
            raise ValidationError(f"{field} exceeds the maximum length")
        return text


__all__ = ["TodoFollowerService"]
