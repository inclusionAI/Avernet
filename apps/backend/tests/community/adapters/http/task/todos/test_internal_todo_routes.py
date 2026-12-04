"""Contract coverage for the internal Todo route mirrors."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module, singleton

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.task.todos.internal_router import (
    router as todo_internal_router,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.core.task.todos.models import TodoPage, TodoRecord, TodoStatus
from tests.community.framework.coverage_gate import _walk_apiroutes


_INTERNAL_PREFIX = "/api/v1/collaboration/tasks"


class _Bindings(Module):
    def __init__(self, service: MagicMock) -> None:
        self._service = service

    def configure(self, binder) -> None:
        binder.bind(TodoServiceProtocol, to=self._service, scope=singleton)


def _todo() -> TodoRecord:
    now = datetime(2026, 11, 26, tzinfo=timezone.utc)
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="Review release",
        description="Check the migration",
        bot_id="bot_1",
        bot_name="Release Bot",
        status=TodoStatus.PENDING,
        collab_context_id=None,
        created_by="149844",
        created_at=now,
        updated_at=now,
    )


def _client(service: MagicMock) -> TestClient:
    app = FastAPI()
    app.include_router(todo_internal_router, prefix=_INTERNAL_PREFIX)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id="provider-user-1",
        staffId="149844",
        operatorName="owner",
    )
    attach_injector(app, Injector([_Bindings(service)]))
    return TestClient(app)


@pytest.mark.unit
def test_internal_todo_routes_precede_legacy_task_id_route() -> None:
    """Static Todo names must not be consumed by ``/{task_id}`` lookup."""
    from agentclaw.community.adapters.http.app import app

    paths = [
        path
        for path, route in _walk_apiroutes(app.routes)
        if route.methods & {"GET"}
    ]
    todo_index = paths.index("/api/v1/collaboration/tasks/todos")
    task_index = paths.index("/api/v1/collaboration/tasks/{task_id}")

    assert todo_index < task_index


@pytest.mark.unit
def test_internal_list_todos_uses_authenticated_staff_id() -> None:
    service = MagicMock(spec=TodoServiceProtocol)
    service.list_todos.return_value = TodoPage(total=1, items=(_todo(),))

    response = _client(service).get(
        "/api/v1/collaboration/tasks/todos",
        params={
            "user_id": "149844",
            "space_id": 7,
            "page": 1,
            "page_size": 10,
        },
    )

    assert response.status_code == 200, response.text
    payload = response.json()["data"]
    assert payload["total"] == 1
    assert payload["items"][0]["todo_id"] == "todo_1"
    service.list_todos.assert_called_once_with(
        space_id=7,
        actor_id="149844",
        keyword=None,
        status=None,
        bot_id=None,
        template_id=None,
        page=1,
        page_size=10,
    )


@pytest.mark.unit
def test_internal_list_todos_rejects_named_user_mismatch() -> None:
    service = MagicMock(spec=TodoServiceProtocol)

    response = _client(service).get(
        "/api/v1/collaboration/tasks/todos",
        params={
            "user_id": "someone-else",
            "space_id": 7,
            "page": 1,
            "page_size": 10,
        },
    )

    assert response.status_code == 403, response.text
    service.list_todos.assert_not_called()
