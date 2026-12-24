"""Per-endpoint coverage for Todo follow / unfollow routes.

The route, request schema and response envelope stay real; only the follower
service boundary is stood in for so each case drives one declared outcome.
The internal ``/api/v1`` mirror clones these public cases automatically.
"""

from __future__ import annotations

from agentclaw.community.api.task.todo_follower_service import (
    TodoFollowerServiceProtocol,
)
from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError
from agentclaw.community.core.task.todos.follower_models import TodoFollowerState
from tests.community.endpoints.todo_endpoint_support import (
    USER_ID,
    enable_public_auth,
    principal_headers,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_failing_method,
    bind_overrides,
    endpoint_test,
)

_TODO_ID = "todo_follow_endpoint_1"
_PATH = "/openapi/v1/collaboration/tasks/todos/{todo_id}/follow"
_INPUT = CaseInput(
    path_params={"todo_id": _TODO_ID},
    query_params={"user_id": USER_ID},
    headers=principal_headers(),
)


def _state(*, is_following: bool) -> TodoFollowerState:
    return TodoFollowerState(
        todo_id=_TODO_ID,
        user_id=USER_ID,
        is_following=is_following,
        is_owner=False,
        is_related=is_following,
        follower_count=1 if is_following else 0,
    )


def _seed_follow_happy(world) -> None:
    enable_public_auth(world)

    def follow_todo(_self, *, todo_id, actor_id, actor_name=None, env=None):
        return _state(is_following=True)

    bind_overrides(world, TodoFollowerServiceProtocol, {"follow_todo": follow_todo})


def _seed_unfollow_happy(world) -> None:
    enable_public_auth(world)

    def unfollow_todo(_self, *, todo_id, actor_id, env=None):
        return _state(is_following=False)

    bind_overrides(
        world, TodoFollowerServiceProtocol, {"unfollow_todo": unfollow_todo}
    )


def _seed_follow_denied(world) -> None:
    enable_public_auth(world)
    bind_failing_method(
        world,
        TodoFollowerServiceProtocol,
        "follow_todo",
        SpaceAccessDeniedError("space membership required"),
    )


def _seed_unfollow_denied(world) -> None:
    enable_public_auth(world)
    bind_failing_method(
        world,
        TodoFollowerServiceProtocol,
        "unfollow_todo",
        SpaceAccessDeniedError("space membership required"),
    )


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="follow",
    input=_INPUT,
    seed=_seed_follow_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "todo_id": _TODO_ID,
                "user_id": USER_ID,
                "is_following": True,
                "is_owner": False,
                "is_related": True,
                "follower_count": 1,
            },
        },
    ),
)
def follow_todo_happy():
    """The caller's own follow relation is returned as active."""


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="follow_denied",
    input=_INPUT,
    seed=_seed_follow_denied,
    expect=ExpectError(status=403),
)
def follow_todo_denied():
    """A caller outside the Todo's Space cannot create a follow relation."""


@endpoint_test(
    method="DELETE",
    path=_PATH,
    scenario="unfollow",
    input=_INPUT,
    seed=_seed_unfollow_happy,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "todo_id": _TODO_ID,
                "user_id": USER_ID,
                "is_following": False,
                "is_owner": False,
                "is_related": False,
                "follower_count": 0,
            },
        },
    ),
)
def unfollow_todo_happy():
    """Cancelling the caller's own relation clears the active follow state."""


@endpoint_test(
    method="DELETE",
    path=_PATH,
    scenario="unfollow_denied",
    input=_INPUT,
    seed=_seed_unfollow_denied,
    expect=ExpectError(status=403),
)
def unfollow_todo_denied():
    """A caller outside the Todo's Space cannot cancel a follow relation."""
