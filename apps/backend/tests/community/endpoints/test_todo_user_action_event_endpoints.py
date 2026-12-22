"""Per-endpoint coverage for the Todo user-action metrics endpoint."""

from __future__ import annotations

import time
from datetime import date, datetime

import jwt

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.task.todo_user_action_event_service import (
    TodoUserActionEventServiceProtocol,
)
from agentclaw.community.core.task.todos.user_action_event_models import (
    TodoUserActionEventAppendResult,
    TodoUserActionEventName,
    TodoUserActionEventRecord,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    bind_overrides,
    endpoint_test,
)


_USER_ID = "todo-user-action-user"
_EVENT_ID = "user_action_endpoint_event_1"
_SPACE_ID = 7
_SIGNING_KEY = "todo-user-action-endpoint-signing-key-at-least-32-bytes"
_PATH = "/openapi/v1/collaboration/tasks/todos/user-action-events"


class _Secret:
    secret_user = "test"
    secret_value = _SIGNING_KEY


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret()


def _principal_headers() -> dict[str, str]:
    now = int(time.time())
    principal_value = jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 60 * 60,
            "principals": [
                {
                    "type": "user",
                    "tenant": "todo-user-action-test",
                    "subject": {
                        "id": _USER_ID,
                        "username": "todo-user-action-user@example.com",
                    },
                }
            ],
        },
        _SIGNING_KEY,
        algorithm="HS256",
    )
    return {PRINCIPAL_HEADER: principal_value}


def _enable_public_auth(_world) -> None:
    init_principal_verifier_config(_Resolver(), "test-key", strict=False)


def _bind_user_action_service(world) -> None:
    """Stand in only at the service boundary; the route and schema stay real."""

    async def record_event(
        _self,
        *,
        event_id: str,
        event_name: str,
        actor_id: str,
        space_id: int | None = None,
        todo_id: str | None = None,
    ) -> TodoUserActionEventAppendResult:
        return TodoUserActionEventAppendResult(
            event=TodoUserActionEventRecord(
                event_id=event_id,
                event_name=TodoUserActionEventName(event_name),
                actor_id=actor_id,
                space_id=space_id,
                todo_id=todo_id,
                occurred_at=datetime(2026, 12, 21, 8, 30),
                stat_date=date(2026, 12, 21),
            ),
            created=True,
        )

    bind_overrides(
        world,
        TodoUserActionEventServiceProtocol,
        {"record_event": record_event},
    )


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="record_event",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body={
            "event_id": _EVENT_ID,
            "event_name": "todo_list_view",
            "space_id": _SPACE_ID,
        },
    ),
    seed=lambda world: (
        _enable_public_auth(world),
        _bind_user_action_service(world),
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "event_id": _EVENT_ID,
                "event_name": "todo_list_view",
                "created": True,
            },
        },
    ),
)
def record_todo_user_action_event_ok():
    """A verified Human records one product-level Todo list-view action."""


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="unsupported_event",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body={
            "event_id": _EVENT_ID,
            "event_name": "not_a_todo_event",
            "space_id": _SPACE_ID,
        },
    ),
    seed=_enable_public_auth,
    expect=ExpectError(status=422),
)
def record_todo_user_action_event_rejects_unsupported_event():
    """The schema keeps the measured action set closed."""
