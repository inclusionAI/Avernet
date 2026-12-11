"""Per-endpoint coverage for the targeted Todo Product state synchronization."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import jwt
from injector import singleton

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.task.todo_product_state_sync_service import (
    TodoProductStateSyncServiceProtocol,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.models import (
    SpaceMemberRecord,
    SpaceRecord,
    SpaceRole,
    SpaceType,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_USER_ID = "todo-state-sync-user"
_SPACE_ID = 1
_BOT_ID = "todo-state-bot"
_NOW = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)
_SIGNING_KEY = "todo-state-signing-key-with-32-bytes!"


class _Secret:
    secret_user = "test"
    secret_value = _SIGNING_KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal_headers() -> dict[str, str]:
    now = int(time.time())
    value = jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 60 * 60,
            "principals": [
                {
                    "type": "user",
                    "tenant": "todo-state-endpoint-test",
                    "subject": {
                        "id": _USER_ID,
                        "username": "todo-state-user@example.com",
                    },
                }
            ],
        },
        _SIGNING_KEY,
        algorithm="HS256",
    )
    return {PRINCIPAL_HEADER: value}


_SPACE = SpaceRecord(
    id=_SPACE_ID,
    space_code="todo-state-space",
    space_type=SpaceType.TEAM,
    name="Todo State Space",
    personal_owner_id=None,
    env="",
    created_by=_USER_ID,
    updated_by=_USER_ID,
    gmt_created=_NOW,
    gmt_modified=_NOW,
)
_MEMBER = SpaceMemberRecord(
    id=1,
    space_id=_SPACE_ID,
    user_id=_USER_ID,
    user_name="Todo State User",
    role=SpaceRole.MEMBER,
    env="",
    created_by=_USER_ID,
    gmt_created=_NOW,
    gmt_modified=_NOW,
)


def _enable_public_auth(_world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


class _FixedSpaceAccess:
    def get_space_role(self, *, space_id: int, user_id: str) -> SpaceRole | None:
        if space_id == _SPACE_ID and user_id == _USER_ID:
            return _MEMBER.role
        return None

    def require_space_member(self, **_kwargs):
        return _SPACE, _MEMBER


class _FixedBots:
    def list_live_by_bot_id(self, bot_id: str):
        return (
            {
                "bot_id": bot_id,
                "bot_name": "Todo State Bot",
                "space_id": _SPACE_ID,
                "owner_id": _USER_ID,
            },
        )


class _FixedTodos:
    def __init__(self) -> None:
        self.todo = TodoRecord(
            todo_id="todo_state_1",
            space_id=_SPACE_ID,
            title="Sync Todo",
            description="Reconcile runtime state",
            bot_id=_BOT_ID,
            bot_name="Todo State Bot",
            status=TodoStatus.IN_PROGRESS,
            collab_context_id=None,
            created_by=_USER_ID,
            owner_id=_USER_ID,
            product_collet_id=22,
            created_at=_NOW,
            updated_at=_NOW,
        )

    def get_todo(self, **kwargs: Any) -> TodoRecord:
        if self.todo.todo_id != kwargs["todo_id"]:
            from agentclaw.community.core.task.todos.errors import TodoNotFoundError

            raise TodoNotFoundError(f"Todo {kwargs['todo_id']} not found")
        return self.todo

    def get_source_binding(self, *, todo_id: str):
        return None

    def list_stages(self, *, todo_id: str):
        return ()


class _FixedStateSync:
    async def sync_todo(self, **_kwargs: Any):
        from agentclaw.community.core.task.todos.product_state_sync_models import (
            TodoProductStateSyncResult,
        )
        from agentclaw.community.core.task.todos.notification_models import (
            TodoNotificationPublishStatus,
        )

        return TodoProductStateSyncResult(
            todo_id="todo_state_1",
            synced=True,
            transitioned=False,
            notification_status=TodoNotificationPublishStatus.ALREADY_PUBLISHED,
        )


def _seed(world) -> None:
    _enable_public_auth(world)
    binder = world.injector.binder
    binder.bind(TodoRepositoryProtocol, to=_FixedTodos(), scope=singleton)
    binder.bind(SpaceAccessServiceProtocol, to=_FixedSpaceAccess(), scope=singleton)
    binder.bind(BotRepository, to=_FixedBots(), scope=singleton)
    binder.bind(
        TodoProductStateSyncServiceProtocol,
        to=_FixedStateSync(),
        scope=singleton,
    )


_PUBLIC_INPUT = CaseInput(
    path_params={"todo_id": "todo_state_1"},
    query_params={"user_id": _USER_ID},
    headers=_principal_headers(),
)


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    scenario="sync",
    input=_PUBLIC_INPUT,
    seed=_seed,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "data": {
                "todo_id": "todo_state_1",
                "synced": True,
                "transitioned": False,
                "notification_status": "already_published",
            }
        },
    ),
)
def sync_public_todo_state_ok():
    """The verified owner can directly reconcile one Product Todo."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": "todo_state_1"},
        query_params={"user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_seed,
    expect=ExpectError(status=403),
)
def sync_public_todo_state_forbidden():
    """The sync trigger cannot be sent with another Human's identity."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    scenario="sync",
    input=CaseInput(
        path_params={"todo_id": "todo_state_1"},
        query_params={"user_id": _USER_ID},
        headers={"x-user-id": _USER_ID},
    ),
    seed=_seed,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "data": {
                "todo_id": "todo_state_1",
                "synced": True,
                "transitioned": False,
                "notification_status": "already_published",
            }
        },
    ),
)
def sync_internal_todo_state_ok():
    """The browser boundary reuses the same targeted synchronization contract."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": "todo_state_1"},
        query_params={"user_id": "someone-else"},
        headers={"x-user-id": _USER_ID},
    ),
    seed=_seed,
    expect=ExpectError(status=403),
)
def sync_internal_todo_state_forbidden():
    """The internal caller cannot request reconciliation as another user."""
