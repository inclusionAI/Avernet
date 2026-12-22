from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.task.todos.artifact_routes import (
    CompleteTodoRequest,
    complete_todo_execution,
    ReportTodoArtifactRequest,
    report_todo_artifact,
    upload_todo_artifact_file,
    router,
)
from agentclaw.community.api.task.todo_artifact_query_service import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactDownload,
    TodoArtifactKind,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.source_models import TodoSourceSnapshot
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import TodoRepositoryProtocol
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.plugin_api.auth import AuthPlugin

NOW = datetime(2026, 11, 12, tzinfo=timezone.utc)


def _request(path: str, *, method: str = "POST") -> Request:
    request = Request(scope={"type": "http", "method": method, "path": path})
    request.state.trace_id = "trace-todo-artifact"
    return request


def test_bot_stage_outcome_route_is_not_exposed():
    assert not any(route.path.endswith("/outcome") for route in router.routes)


def _record(kind: TodoArtifactKind, content: dict[str, object]) -> TodoArtifactRecord:
    return TodoArtifactRecord(
        artifact_id="todoartifact_1",
        todo_id="todo_1",
        collab_context_id="context_1",
        execution_id="todoexec_1",
        artifact_name="Result",
        artifact_kind=kind,
        content=content,
        content_hash="hash",
        creator="bot_1",
        created_at=NOW,
        updated_at=NOW,
    )


class _Service:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def report_artifact(self, **kwargs):
        self.calls.append(("report", kwargs))
        return _record(
            TodoArtifactKind.TEXT,
            {"kind": "text", "text": "done", "is_final_artifact": True},
        )

    def report_completion(self, **kwargs):
        self.calls.append(("complete", kwargs))

    def upload_file(self, **kwargs):
        self.calls.append(("upload", kwargs))
        return _record(
            TodoArtifactKind.FILE,
            {
                "kind": "file",
                "storage_id": "task-artifacts/todos/todo_1/object",
                "file_name": "report.txt",
                "file_type": "text/plain",
                "size": 7,
                "is_final_artifact": False,
            },
        )


class _QueryService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def list_artifacts_for_execution(self, **kwargs):
        self.calls.append(("list_for_execution", kwargs))
        return (_record(TodoArtifactKind.TEXT, {"kind": "text", "text": "done"}),)

    async def get_source_for_execution(self, **kwargs):
        self.calls.append(("source_for_execution", kwargs))
        return TodoSourceSnapshot(
            source_type="dima",
            source_import_mode="manual",
            source_metadata={"status": "处理中"},
            source_url="https://dima.example.invalid/work-items/123",
        )

    async def read_file_for_execution(self, **kwargs):
        self.calls.append(("read_for_execution", kwargs))
        return TodoArtifactDownload(
            record=_record(
                TodoArtifactKind.FILE,
                {
                    "kind": "file",
                    "file_name": "结果 文件.txt",
                    "file_type": "text/plain",
                },
            ),
            payload=b"file bytes",
        )

    async def get_source(self, **kwargs):
        self.calls.append(("source", kwargs))
        return TodoSourceSnapshot(source_type="manual")

    async def list_artifacts(self, **kwargs):
        self.calls.append(("list", kwargs))
        return (_record(TodoArtifactKind.TEXT, {"kind": "text", "text": "done"}),)

    async def read_file(self, **kwargs):
        self.calls.append(("read", kwargs))
        return TodoArtifactDownload(
            record=_record(
                TodoArtifactKind.FILE,
                {
                    "kind": "file",
                    "file_name": "结果 文件.txt",
                    "file_type": "text/plain",
                },
            ),
            payload=b"file bytes",
        )


class _RejectingAuth:
    def __init__(self) -> None:
        self.calls = 0

    async def resolve_user_from_request(self, _ctx):
        self.calls += 1
        raise AssertionError("Agent artifact reads must not resolve browser login")


class _ArtifactBotRepository:
    def __init__(self, bots: list[dict[str, object]] | None = None) -> None:
        self.bots = bots or []

    def list_live_by_bot_id(self, bot_id: str) -> list[dict[str, object]]:
        return [bot for bot in self.bots if bot.get("bot_id") == bot_id]


class _ArtifactTodoRepository:
    def __init__(self, todo: TodoRecord | None = None) -> None:
        self.todo = todo or TodoRecord(
            todo_id="todo_1",
            space_id=7,
            title="Todo",
            description="Todo",
            bot_id="bot_1",
            bot_name="Bot",
            status=TodoStatus.IN_PROGRESS,
            collab_context_id=None,
            created_by="owner_1",
            created_at=NOW,
            updated_at=NOW,
        )

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        assert todo_id == self.todo.todo_id
        return self.todo


class _ArtifactSpaceAccess:
    def __init__(self, *, members: set[str] | None = None) -> None:
        self.members = {"owner_1"} if members is None else members

    def require_space(self, *, space_id: int, env: str | None = None) -> object:
        assert space_id == 7
        return object()

    def require_space_member(
        self, *, space_id: int, user_id: str, env: str | None = None
    ) -> tuple[object, object]:
        assert space_id == 7
        if user_id not in self.members:
            from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError

            raise SpaceAccessDeniedError("space membership required")
        return object(), object()


def _agent_read_app(
    service: _QueryService,
    auth: _RejectingAuth,
    *,
    bot_repository: _ArtifactBotRepository | None = None,
    todo_repository: _ArtifactTodoRepository | None = None,
    space_access: _ArtifactSpaceAccess | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    injector = Injector()
    injector.binder.bind(TodoArtifactQueryServiceProtocol, to=service)
    injector.binder.bind(AuthPlugin, to=auth)
    injector.binder.bind(BotRepository, to=bot_repository or _ArtifactBotRepository())
    injector.binder.bind(
        TodoRepositoryProtocol, to=todo_repository or _ArtifactTodoRepository()
    )
    injector.binder.bind(
        SpaceAccessServiceProtocol, to=space_access or _ArtifactSpaceAccess()
    )
    attach_injector(app, injector)
    return app


def test_agent_lists_artifacts_without_browser_login():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts",
            params={
                "todo_execution_id": "todoexec_1",
                "include_history": "false",
            },
            headers={"X-Todo-Execution-Token": "secret-token"},
        )

    assert response.status_code == 200
    assert response.json()["data"][0]["artifact_id"] == "todoartifact_1"
    assert service.calls == [
        (
            "list_for_execution",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
                "include_history": False,
            },
        )
    ]
    assert auth.calls == 0


def test_bot_viewer_lists_artifacts_without_cookie_or_execution_token():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(
        _agent_read_app(
            service,
            auth,
            bot_repository=_ArtifactBotRepository(
                [{"bot_id": "bot_viewer", "owner_id": "owner_1", "space_id": 999}]
            ),
        )
    ) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts",
            params={
                "viewer_author_type": "BOT",
                "viewer_author_id": "bot_viewer",
            },
        )

    assert response.status_code == 200
    assert response.json()["data"][0]["artifact_id"] == "todoartifact_1"
    assert service.calls == [
        (
            "list",
            {"todo_id": "todo_1", "actor_id": "owner_1", "include_history": False},
        )
    ]
    assert auth.calls == 0


def test_bot_viewer_reads_source_without_cookie_or_execution_token():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(
        _agent_read_app(
            service,
            auth,
            bot_repository=_ArtifactBotRepository(
                [{"bot_id": "bot_viewer", "owner_id": "owner_1", "space_id": 999}]
            ),
        )
    ) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/source",
            params={
                "viewer_author_type": "BOT",
                "viewer_author_id": "bot_viewer",
            },
        )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "source_type": "manual",
        "source_import_mode": None,
        "source_metadata": {},
        "source_url": None,
    }
    assert service.calls == [
        ("source", {"todo_id": "todo_1", "actor_id": "owner_1"})
    ]
    assert auth.calls == 0


def test_bot_viewer_reads_artifact_content_without_cookie_or_execution_token():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(
        _agent_read_app(
            service,
            auth,
            bot_repository=_ArtifactBotRepository(
                [{"bot_id": "bot_viewer", "owner_id": "owner_1", "space_id": 999}]
            ),
        )
    ) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts/todoartifact_1/content",
            params={
                "viewer_author_type": "BOT",
                "viewer_author_id": "bot_viewer",
            },
        )

    assert response.status_code == 200
    assert response.content == b"file bytes"
    assert service.calls == [
        (
            "read",
            {
                "todo_id": "todo_1",
                "artifact_id": "todoartifact_1",
                "actor_id": "owner_1",
            },
        )
    ]
    assert auth.calls == 0


def test_bot_viewer_requires_owner_membership_in_todo_space():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(
        _agent_read_app(
            service,
            auth,
            bot_repository=_ArtifactBotRepository(
                [{"bot_id": "bot_viewer", "owner_id": "not-a-member"}]
            ),
            space_access=_ArtifactSpaceAccess(members={"owner_1"}),
        )
    ) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts",
            params={
                "viewer_author_type": "BOT",
                "viewer_author_id": "bot_viewer",
            },
        )

    assert response.status_code == 403
    assert service.calls == []
    assert auth.calls == 0


def test_agent_reads_todo_source_without_browser_login():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/source",
            params={"todo_execution_id": "todoexec_1"},
            headers={"X-Todo-Execution-Token": "secret-token"},
        )

    assert response.status_code == 200
    assert response.json()["data"] == {
        "source_type": "dima",
        "source_import_mode": "manual",
        "source_metadata": {"status": "处理中"},
        "source_url": "https://dima.example.invalid/work-items/123",
    }
    assert service.calls == [
        (
            "source_for_execution",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
            },
        )
    ]
    assert auth.calls == 0


@pytest.mark.parametrize(
    ("params", "headers"),
    [
        ({"todo_execution_id": "todoexec_1"}, {}),
        ({}, {"X-Todo-Execution-Token": "secret-token"}),
    ],
)
def test_agent_source_read_requires_complete_execution_credential(params, headers):
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/source",
            params=params,
            headers=headers,
        )

    assert response.status_code == 422
    assert service.calls == []
    assert auth.calls == 0


def test_agent_source_read_requires_an_access_mode():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/source",
        )

    assert response.status_code == 422
    assert service.calls == []
    assert auth.calls == 0


def test_agent_reads_artifact_file_without_browser_login():
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts/todoartifact_1/content",
            params={"todo_execution_id": "todoexec_1"},
            headers={"X-Todo-Execution-Token": "secret-token"},
        )

    assert response.status_code == 200
    assert response.content == b"file bytes"
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert (
        "filename*=UTF-8''%E7%BB%93%E6%9E%9C%20%E6%96%87%E4%BB%B6.txt"
        in (response.headers["content-disposition"])
    )
    assert service.calls == [
        (
            "read_for_execution",
            {
                "todo_id": "todo_1",
                "artifact_id": "todoartifact_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
            },
        )
    ]
    assert auth.calls == 0


@pytest.mark.parametrize(
    ("params", "headers"),
    [
        ({"todo_execution_id": "todoexec_1"}, {}),
        ({}, {"X-Todo-Execution-Token": "secret-token"}),
    ],
)
def test_agent_artifact_read_requires_complete_execution_credential(params, headers):
    service = _QueryService()
    auth = _RejectingAuth()

    with TestClient(_agent_read_app(service, auth)) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts",
            params=params,
            headers=headers,
        )

    assert response.status_code == 422
    assert service.calls == []
    assert auth.calls == 0


@pytest.mark.asyncio
async def test_report_route_passes_execution_credential_and_returns_public_record():
    service = _Service()

    response = await report_todo_artifact(
        todo_id="todo_1",
        body=ReportTodoArtifactRequest(
            todo_execution_id="todoexec_1",
            collab_context_id="context_from_untrusted_legacy_client",
            artifact_name="Result",
            kind="text",
            content={"text": "done"},
            is_final_artifact=True,
        ),
        request=_request("/api/v1/collaboration/tasks/todos/todo_1/report"),
        execution_token="secret-token",
        service=service,
    )

    assert response.request_id == "trace-todo-artifact"
    assert response.data.kind.value == TodoArtifactKind.TEXT.value
    assert response.data.todo_execution_id == "todoexec_1"
    assert not hasattr(response.data, "execution_id")
    assert response.data.content == {
        "kind": "text",
        "text": "done",
        "is_final_artifact": True,
    }
    assert service.calls == [
        (
            "report",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
                "artifact_name": "Result",
                "artifact_kind": "text",
                "content": {"text": "done"},
                "is_final_artifact": True,
            },
        )
    ]


@pytest.mark.asyncio
async def test_complete_route_passes_execution_credential_and_returns_acknowledgement():
    service = _Service()

    response = await complete_todo_execution(
        todo_id="todo_1",
        body=CompleteTodoRequest(
            todo_execution_id="todoexec_1",
            collab_context_id="context_from_untrusted_legacy_client",
            summary="Implementation completed and verified.",
            result={"verification": "passed", "pr_url": "https://example.test/pr/1"},
        ),
        request=_request("/api/v1/collaboration/tasks/todos/todo_1/complete"),
        execution_token="secret-token",
        service=service,
    )

    assert response.request_id == "trace-todo-artifact"
    assert response.data.accepted is True
    assert response.data.todo_id == "todo_1"
    assert response.data.todo_execution_id == "todoexec_1"
    assert service.calls == [
        (
            "complete",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
                "summary": "Implementation completed and verified.",
                "result": {
                    "verification": "passed",
                    "pr_url": "https://example.test/pr/1",
                },
            },
        )
    ]


def test_complete_request_accepts_legacy_execution_id_during_compatibility_window():
    body = CompleteTodoRequest(
        execution_id="todoexec_legacy",
        collab_context_id="context_legacy",
    )

    assert body.todo_execution_id == "todoexec_legacy"


def test_complete_request_defaults_completion_content_for_legacy_clients():
    body = CompleteTodoRequest(
        todo_execution_id="todoexec_legacy",
        collab_context_id="context_legacy",
    )

    assert body.summary is None
    assert body.result == {}


def test_complete_request_rejects_conflicting_execution_identifiers():
    with pytest.raises(ValueError, match="must match"):
        CompleteTodoRequest(
            todo_execution_id="todoexec_new",
            execution_id="todoexec_old",
        )


def test_report_request_accepts_legacy_execution_id_during_compatibility_window():
    body = ReportTodoArtifactRequest(
        execution_id="todoexec_legacy",
        collab_context_id="context_legacy",
        artifact_name="Result",
        kind="text",
        content={"text": "done"},
    )

    assert body.todo_execution_id == "todoexec_legacy"


def test_report_request_rejects_conflicting_execution_identifiers():
    with pytest.raises(ValueError, match="must match"):
        ReportTodoArtifactRequest(
            todo_execution_id="todoexec_new",
            execution_id="todoexec_old",
            artifact_name="Result",
            kind="text",
            content={"text": "done"},
        )


@pytest.mark.asyncio
async def test_file_route_passes_multipart_fields_and_hides_storage_id():
    service = _Service()
    upload = UploadFile(
        filename="report.txt",
        file=BytesIO(b"content"),
        headers={"content-type": "text/plain"},
    )

    response = await upload_todo_artifact_file(
        todo_id="todo_1",
        request=_request(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts/object-file"
        ),
        execution_token="secret-token",
        todo_execution_id="todoexec_1",
        execution_id=None,
        collab_context_id="context_from_untrusted_legacy_client",
        artifact_name="Result",
        is_final_artifact=False,
        file=upload,
        service=service,
    )

    assert response.data.kind.value == TodoArtifactKind.FILE.value
    assert "storage_id" not in response.data.content
    assert service.calls == [
        (
            "upload",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
                "execution_token": "secret-token",
                "artifact_name": "Result",
                "file_name": "report.txt",
                "content_type": "text/plain",
                "payload": b"content",
                "is_final_artifact": False,
            },
        )
    ]


@pytest.mark.asyncio
async def test_file_route_accepts_legacy_execution_id_during_compatibility_window():
    service = _Service()
    upload = UploadFile(
        filename="legacy.txt",
        file=BytesIO(b"legacy"),
        headers={"content-type": "text/plain"},
    )

    await upload_todo_artifact_file(
        todo_id="todo_1",
        request=_request(
            "/api/v1/collaboration/tasks/todos/todo_1/artifacts/object-file"
        ),
        execution_token="secret-token",
        todo_execution_id=None,
        execution_id="todoexec_legacy",
        collab_context_id="context_legacy_ignored",
        artifact_name="Legacy Result",
        is_final_artifact=True,
        file=upload,
        service=service,
    )

    assert service.calls == [
        (
            "upload",
            {
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_legacy",
                "execution_token": "secret-token",
                "artifact_name": "Legacy Result",
                "file_name": "legacy.txt",
                "content_type": "text/plain",
                "payload": b"legacy",
                "is_final_artifact": True,
            },
        )
    ]


@pytest.mark.asyncio
async def test_file_route_rejects_conflicting_execution_identifiers():
    service = _Service()
    upload = UploadFile(filename="report.txt", file=BytesIO(b"content"))

    with pytest.raises(HTTPException) as exc_info:
        await upload_todo_artifact_file(
            todo_id="todo_1",
            request=_request(
                "/api/v1/collaboration/tasks/todos/todo_1/artifacts/object-file"
            ),
            execution_token="secret-token",
            todo_execution_id="todoexec_new",
            execution_id="todoexec_old",
            collab_context_id=None,
            artifact_name="Result",
            is_final_artifact=False,
            file=upload,
            service=service,
        )

    assert exc_info.value.status_code == 422
    assert "must match" in str(exc_info.value.detail)
    assert service.calls == []
