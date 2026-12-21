"""Per-endpoint coverage for the public Todo workbench surface."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any

import jwt
from injector import singleton

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.task.todo_artifact_query_service import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.api.task.todo_artifact_service import (
    TodoArtifactServiceProtocol,
)
from agentclaw.community.api.task.todo_source_service import (
    TodoSourceServiceProtocol,
)
from agentclaw.community.api.task.todo_usage_stats_service import (
    TodoUsageStatsServiceProtocol,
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
from agentclaw.community.core.task.todos.errors import (
    TodoNotFoundError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactDownload,
    TodoArtifactKind,
    TodoArtifactRecord,
    TodoExecutionCredential,
)
from agentclaw.community.core.task.todos.models import (
    AcceptanceVerdict,
    TodoPage,
    TodoRecord,
    TodoStatus,
)
from agentclaw.community.core.task.todos.product_creation_models import (
    EnsureProductColletResult,
    TodoProductColletStatus,
)
from agentclaw.community.core.task.todos.product_creation_protocol import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.core.task.todos.source_models import (
    TodoSourceDraft,
    TodoSourceInput,
    TodoSourceProject,
    TodoSourceWorkItem,
    TodoSourceSnapshot,
)
from agentclaw.community.core.task.todos.stage_models import TodoStageRecord
from agentclaw.community.core.task.todos.usage_stats_models import (
    TodoUsageAction,
    TodoUsageEventRecord,
    TodoUsageQueryResult,
    TodoUsageStat,
)
from agentclaw.community.core.task.todos.collaboration.protocol import (
    TodoCollaborationContextRequest,
    TodoCollaborationEventRequest,
    TodoCollaborationPort,
)
from tests.community.core.task.todos.collaboration.fakes import (
    FakeTodoCollaborationPort,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_USER_ID = "todo-endpoint-user"
_SPACE_ID = 1
_BOT_ID = "todo-bot"
_NOW = datetime(2026, 11, 10, 8, 0, tzinfo=timezone.utc)
_SIGNING_KEY = "todo-endpoint-signing-key-at-least-32-bytes"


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
                    "tenant": "todo-endpoint-test",
                    "subject": {
                        "id": _USER_ID,
                        "username": "todo-endpoint-user@example.com",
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


_SPACE = SpaceRecord(
    id=_SPACE_ID,
    space_code="todo-space",
    space_type=SpaceType.TEAM,
    name="Todo Endpoint Space",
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
    user_name="Todo User",
    role=SpaceRole.MEMBER,
    env="",
    created_by=_USER_ID,
    gmt_created=_NOW,
    gmt_modified=_NOW,
)


class _FixedSpaceAccess:
    def get_space_role(self, *, space_id: int, user_id: str) -> SpaceRole | None:
        if space_id == _SPACE_ID and user_id == _USER_ID:
            return _MEMBER.role
        return None

    def require_space_member(self, **_kwargs):
        return _SPACE, _MEMBER


class _FixedBots:
    def list_live_by_bot_id(self, bot_id: str):
        return [
            {
                "bot_id": bot_id,
                "bot_name": "Todo Endpoint Bot",
                "space_id": _SPACE_ID,
                "owner_id": _USER_ID,
                "active_engine": "openclaw",
            }
        ]


def _artifact_record(
    *, kind: TodoArtifactKind = TodoArtifactKind.TEXT
) -> TodoArtifactRecord:
    content: dict[str, object]
    if kind is TodoArtifactKind.FILE:
        content = {
            "kind": "file",
            "storage_id": "task-artifacts/todos/todo_1/report.txt",
            "file_name": "report.txt",
            "file_type": "text/plain",
            "size": 6,
            "is_final_artifact": True,
        }
    else:
        content = {
            "kind": "text",
            "text": "done",
            "is_final_artifact": True,
        }
    return TodoArtifactRecord(
        artifact_id="todoartifact_1",
        todo_id="todo_1",
        collab_context_id="context_todo_1",
        execution_id="todoexec_1",
        artifact_name="Result",
        artifact_kind=kind,
        content=content,
        content_hash="hash",
        creator=_BOT_ID,
        created_at=_NOW,
        updated_at=_NOW,
    )


class _FixedTodoArtifactQuery:
    async def list_artifacts(self, **_kwargs: Any) -> tuple[TodoArtifactRecord, ...]:
        return (_artifact_record(kind=TodoArtifactKind.FILE),)

    async def list_artifacts_for_execution(
        self, **_kwargs: Any
    ) -> tuple[TodoArtifactRecord, ...]:
        return (_artifact_record(kind=TodoArtifactKind.FILE),)

    async def get_source_for_execution(self, **_kwargs: Any) -> TodoSourceSnapshot:
        return TodoSourceSnapshot(
            source_type="dima",
            source_import_mode="manual",
            source_metadata={"status": "处理中"},
            source_url="https://dima.example.invalid/work-items/dima-task-1",
        )

    async def read_file(self, **_kwargs: Any) -> TodoArtifactDownload:
        return TodoArtifactDownload(
            record=_artifact_record(kind=TodoArtifactKind.FILE),
            payload=b"report",
        )

    async def read_file_for_execution(self, **_kwargs: Any) -> TodoArtifactDownload:
        return TodoArtifactDownload(
            record=_artifact_record(kind=TodoArtifactKind.FILE),
            payload=b"report",
        )


class _FixedTodoArtifacts:
    def issue_execution(self, **_kwargs: Any) -> TodoExecutionCredential:
        return TodoExecutionCredential(execution_id="todoexec_1", token="todo-token")

    def bind_run_id(self, **_kwargs: Any) -> None:
        return None

    def complete_execution(self, **_kwargs: Any) -> None:
        return None

    def report_completion(self, **_kwargs: Any) -> None:
        return None

    def report_artifact(self, **_kwargs: Any) -> TodoArtifactRecord:
        return _artifact_record()

    def upload_file(self, **_kwargs: Any) -> TodoArtifactRecord:
        return _artifact_record(kind=TodoArtifactKind.FILE)

    def list_artifacts(self, **_kwargs: Any) -> tuple[TodoArtifactRecord, ...]:
        return (_artifact_record(kind=TodoArtifactKind.FILE),)

    def list_artifacts_for_execution(
        self, **_kwargs: Any
    ) -> tuple[TodoArtifactRecord, ...]:
        return (_artifact_record(kind=TodoArtifactKind.FILE),)

    def read_file(self, **_kwargs: Any) -> TodoArtifactDownload:
        return TodoArtifactDownload(
            record=_artifact_record(kind=TodoArtifactKind.FILE),
            payload=b"report",
        )

    def read_file_for_execution(self, **_kwargs: Any) -> TodoArtifactDownload:
        return TodoArtifactDownload(
            record=_artifact_record(kind=TodoArtifactKind.FILE),
            payload=b"report",
        )


class _FixedProductCreation:
    """Factory for endpoint-slicing; real runtime Product calls stay isolated."""

    def __init__(self, repository: _InMemoryTodos) -> None:
        self._repository = repository

    async def start_product_todo(self, **kwargs: Any) -> TodoRecord:
        todo = self._repository.get_todo(
            todo_id=kwargs["todo_id"],
            actor_id=kwargs["actor_id"],
        )
        if todo.status is not TodoStatus.NOT_STARTED:
            raise TodoStateConflictError("Only not-started Todos can run")
        return _todo(status=TodoStatus.IN_PROGRESS)

    async def ensure_product_collet(self, **_kwargs: Any) -> EnsureProductColletResult:
        return EnsureProductColletResult(
            status=TodoProductColletStatus.READY,
            todo=_todo(status=TodoStatus.IN_PROGRESS),
        )


class _FixedTodoSources:
    def list_projects(self, **_kwargs: Any) -> tuple[TodoSourceProject, ...]:
        return (TodoSourceProject(id="dima-project-1", name="Todo Project"),)

    def list_work_items(self, **kwargs: Any) -> tuple[TodoSourceWorkItem, ...]:
        return (
            TodoSourceWorkItem(
                id="dima-task-1",
                project_id=kwargs["project_id"],
                category="task",
                title="Import this Dima task",
                status="处理中",
                updated_at="2026-11-21T08:00:00Z",
            ),
        )

    def load_work_item_draft(self, **kwargs: Any) -> TodoSourceDraft:
        return TodoSourceDraft(
            source_type="dima",
            project_id=kwargs["project_id"],
            work_item_id=kwargs["work_item_id"],
            category="task",
            title="Import this Dima task",
            description="Full Dima work-item detail",
            source_url="https://dima.example.invalid/work-items/dima-task-1",
            source_updated_at="2026-11-21T08:00:00Z",
        )


def _bind_artifact_world(world) -> None:
    _enable_public_auth(world)
    world.injector.binder.bind(
        TodoArtifactQueryServiceProtocol,
        to=_FixedTodoArtifactQuery(),
        scope=singleton,
    )
    world.injector.binder.bind(
        TodoArtifactServiceProtocol,
        to=_FixedTodoArtifacts(),
        scope=singleton,
    )


def _bind_source_world(world) -> None:
    _enable_public_auth(world)
    world.injector.binder.bind(
        TodoSourceServiceProtocol,
        to=_FixedTodoSources(),
        scope=singleton,
    )


def _todo(
    *,
    status: TodoStatus = TodoStatus.NOT_STARTED,
    context_id: str | None = None,
    todo_id: str = "todo_1",
) -> TodoRecord:
    return TodoRecord(
        todo_id=todo_id,
        space_id=_SPACE_ID,
        title="Endpoint Todo",
        description="Build the Todo workbench",
        bot_id=_BOT_ID,
        bot_name="Todo Endpoint Bot",
        status=status,
        collab_context_id=context_id,
        created_by=_USER_ID,
        created_at=_NOW,
        updated_at=_NOW,
    )


class _InMemoryTodos:
    def __init__(self, todo: TodoRecord | None = None) -> None:
        self.todo = todo or _todo()

    def create_todo(self, **kwargs: Any) -> TodoRecord:
        self.todo = _todo(
            todo_id="todo_created",
            context_id=None,
            status=TodoStatus.NOT_STARTED,
        )
        self.todo = replace(
            self.todo,
            space_id=kwargs["space_id"],
            title=kwargs["title"],
            description=kwargs["description"],
            bot_id=kwargs["bot_id"],
            bot_name=kwargs["bot_name"],
            created_by=kwargs["created_by"],
        )
        return self.todo

    def get_todo(self, **kwargs: Any) -> TodoRecord:
        if self.todo.todo_id != kwargs["todo_id"]:
            raise TodoNotFoundError(f"Todo {kwargs['todo_id']} not found")
        return self.todo

    def get_source_binding(self, *, todo_id: str) -> TodoSourceInput | None:
        return None

    def get_source_bindings(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, TodoSourceInput]:
        return {}

    def get_completed_at_by_todo_ids(
        self, *, todo_ids: tuple[str, ...]
    ) -> dict[str, datetime]:
        return {}

    def list_stages(self, *, todo_id: str) -> tuple[TodoStageRecord, ...]:
        return ()

    def list_todos(self, **kwargs: Any) -> TodoPage:
        if self.todo.space_id != kwargs["space_id"]:
            return TodoPage(total=0, items=())
        status = kwargs.get("status")
        if status is not None and self.todo.status is not status:
            return TodoPage(total=0, items=())
        bot_id = kwargs.get("bot_id")
        if bot_id is not None and self.todo.bot_id != bot_id:
            return TodoPage(total=0, items=())
        keyword = kwargs.get("keyword")
        if keyword and keyword.lower() not in (
            f"{self.todo.title} {self.todo.description} {self.todo.bot_name}".lower()
        ):
            return TodoPage(total=0, items=())
        return TodoPage(total=1, items=(self.todo,))

    def list_todos_by_status(self, **kwargs: Any) -> tuple[TodoRecord, ...]:
        if self.todo.status is not kwargs["status"]:
            return ()
        return (self.todo,)[: kwargs["limit"]]

    def bind_context_if_pending(self, **kwargs: Any) -> TodoRecord:
        if (
            self.todo.status is not TodoStatus.NOT_STARTED
            or self.todo.collab_context_id
        ):
            raise TodoStateConflictError("Todo is not available for context binding")
        self.todo = replace(
            self.todo,
            collab_context_id=kwargs["collab_context_id"],
        )
        return self.todo

    def transition_status(self, **kwargs: Any) -> TodoRecord:
        if self.todo.status is not kwargs["expected_status"]:
            raise TodoStateConflictError("Todo status conflict")
        self.todo = replace(self.todo, status=kwargs["new_status"])
        return self.todo

    def record_acceptance(self, **kwargs: Any) -> TodoRecord:
        self.todo = replace(
            self.todo,
            status=(
                TodoStatus.COMPLETED
                if kwargs["verdict"] is AcceptanceVerdict.APPROVED
                else TodoStatus.PENDING_ACCEPTANCE
            ),
        )
        return self.todo


def _bind_todo_world(
    world,
    *,
    status: TodoStatus = TodoStatus.NOT_STARTED,
    context_id: str | None = None,
    seed_context: bool = False,
    seed_interaction: str | None = None,
) -> tuple[_InMemoryTodos, FakeTodoCollaborationPort]:
    _enable_public_auth(world)
    repository = _InMemoryTodos(_todo(status=status, context_id=context_id))
    collaboration = FakeTodoCollaborationPort()
    binder = world.injector.binder
    binder.bind(TodoRepositoryProtocol, to=repository, scope=singleton)
    binder.bind(SpaceAccessServiceProtocol, to=_FixedSpaceAccess(), scope=singleton)
    binder.bind(BotRepository, to=_FixedBots(), scope=singleton)
    binder.bind(TodoCollaborationPort, to=collaboration, scope=singleton)
    binder.bind(
        TodoProductCreationServiceProtocol,
        to=_FixedProductCreation(repository),
        scope=singleton,
    )
    binder.bind(
        TodoArtifactServiceProtocol,
        to=_FixedTodoArtifacts(),
        scope=singleton,
    )

    if seed_context:
        context = collaboration.create_context(
            TodoCollaborationContextRequest(
                space_id=str(_SPACE_ID),
                environment=_SPACE.env,
                principal_id=_USER_ID,
                product_kind="team_todo",
                workflow_kind="team_todo_execution",
                method_kind="Single",
                executor_id=_BOT_ID,
                executor_owner_id=_USER_ID,
                objective="Build the Todo workbench",
                todo_id="todo_1",
            )
        )
        assert context.collab_context_id == "context_todo_1"
        if status in {TodoStatus.IN_PROGRESS, TodoStatus.PENDING_ACCEPTANCE}:
            context = collaboration.start_context_for_test(
                collab_context_id=context.collab_context_id
            )
        if status is TodoStatus.PENDING_ACCEPTANCE:
            context = collaboration.complete_context(context.collab_context_id)
        if seed_interaction:
            collaboration.append_event(
                collab_context_id=context.collab_context_id,
                request=TodoCollaborationEventRequest(
                    expected_version=context.context_version,
                    event_kind="user_interaction.posted",
                    primitive_type="Message",
                    actor_id=_USER_ID,
                    actor_type="human",
                    parent_event=context.current_event_id,
                    visibility="workspace",
                    payload={"content": seed_interaction},
                ),
            )
    return repository, collaboration


QUERY = {
    "user_id": _USER_ID,
}


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos",
    scenario="list_space_todos",
    input=CaseInput(
        query_params={"space_id": _SPACE_ID, "user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"items": [{"todo_id": "todo_1"}]},
        },
    ),
)
def list_todos_ok():
    """The caller receives one Todo in the current Space."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos",
    scenario="wrong_user",
    input=CaseInput(
        query_params={"space_id": _SPACE_ID, "user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_enable_public_auth,
    expect=ExpectError(status=403),
)
def list_todos_forbidden():
    """The explicit user scope must be the verified principal."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos",
    scenario="create_not_started",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body={
            "space_id": _SPACE_ID,
            "title": "Endpoint Todo",
            "description": "Build the Todo workbench",
            "bot_id": _BOT_ID,
        },
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectSuccess(
        status=201, json_contains={"code": 201000, "data": {"todo_id": "todo_created"}}
    ),
)
def create_todo_ok():
    """A Space member creates a not-started Todo for an eligible Bot."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos",
    scenario="invalid_title",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body={
            "space_id": _SPACE_ID,
            "title": "",
            "description": "Build the Todo workbench",
            "bot_id": _BOT_ID,
        },
    ),
    seed=_enable_public_auth,
    expect=ExpectError(status=422),
)
def create_todo_validation_failed():
    """An empty title is rejected at the public schema boundary."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/sources/dima/projects",
    scenario="list_visible_projects",
    input=CaseInput(
        query_params=QUERY,
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [
                {
                    "id": "dima-project-1",
                    "name": "Todo Project",
                    "kind": "project",
                }
            ],
        },
    ),
)
def list_dima_projects_ok():
    """The authenticated Human can list their visible Dima projects."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/sources/dima/projects",
    scenario="wrong_user",
    input=CaseInput(
        query_params={"user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectError(status=403),
)
def list_dima_projects_forbidden():
    """Dima projects cannot be read through another Human's identity."""


@endpoint_test(
    method="GET",
    path=(
        "/openapi/v1/collaboration/tasks/todos/sources/dima/projects/"
        "{project_id}/work-items"
    ),
    scenario="list_project_work_items",
    input=CaseInput(
        path_params={"project_id": "dima-project-1"},
        query_params={**QUERY, "space_id": _SPACE_ID, "query": "Import"},
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [
                {
                    "id": "dima-task-1",
                    "project_id": "dima-project-1",
                    "category": "task",
                }
            ],
        },
    ),
)
def list_dima_work_items_ok():
    """The authenticated Human can search selectable Dima work items."""


@endpoint_test(
    method="GET",
    path=(
        "/openapi/v1/collaboration/tasks/todos/sources/dima/projects/"
        "{project_id}/work-items"
    ),
    scenario="wrong_user",
    input=CaseInput(
        path_params={"project_id": "dima-project-1"},
        query_params={"user_id": "someone-else", "space_id": _SPACE_ID},
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectError(status=403),
)
def list_dima_work_items_forbidden():
    """Dima work items cannot be searched through another Human's identity."""


@endpoint_test(
    method="GET",
    path=(
        "/openapi/v1/collaboration/tasks/todos/sources/dima/projects/"
        "{project_id}/work-items/{work_item_id}"
    ),
    scenario="load_editable_draft",
    input=CaseInput(
        path_params={
            "project_id": "dima-project-1",
            "work_item_id": "dima-task-1",
        },
        query_params=QUERY,
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "source_type": "dima",
                "project_id": "dima-project-1",
                "work_item_id": "dima-task-1",
                "title": "Import this Dima task",
            },
        },
    ),
)
def get_dima_work_item_draft_ok():
    """One selected Dima item becomes editable Todo fields."""


@endpoint_test(
    method="GET",
    path=(
        "/openapi/v1/collaboration/tasks/todos/sources/dima/projects/"
        "{project_id}/work-items/{work_item_id}"
    ),
    scenario="wrong_user",
    input=CaseInput(
        path_params={
            "project_id": "dima-project-1",
            "work_item_id": "dima-task-1",
        },
        query_params={"user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_bind_source_world,
    expect=ExpectError(status=403),
)
def get_dima_work_item_draft_forbidden():
    """Dima detail cannot be loaded through another Human's identity."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}",
    scenario="get_not_started",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectSuccess(
        status=200,
        json_contains={"code": 200000, "data": {"status": "not_started"}},
    ),
)
def get_todo_ok():
    """The owner reads a not-started Todo."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}",
    scenario="not_found",
    input=CaseInput(
        path_params={"todo_id": "todo_missing"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectError(status=404),
)
def get_todo_not_found():
    """A missing Todo is not exposed as an empty result."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/run",
    scenario="dispatch_not_started",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(
        world, context_id="context_todo_1", seed_context=True
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"status": "in_progress"},
        },
    ),
)
def run_todo_ok():
    """Starting prepares the Product runtime and advances the Todo."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/run",
    scenario="running_todo",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(
        world,
        status=TodoStatus.IN_PROGRESS,
        context_id="context_todo_1",
        seed_context=True,
    ),
    expect=ExpectError(status=409),
)
def run_todo_conflict():
    """A second Run cannot restart an already running Todo."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/events",
    scenario="project_b_events",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(
        world,
        status=TodoStatus.IN_PROGRESS,
        context_id="context_todo_1",
        seed_context=True,
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [
                {"event_type": "task.created"},
                {"event_type": "task.started"},
            ],
        },
    ),
)
def list_todo_events_ok():
    """The complete ordered B event stream is returned through A."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/events",
    scenario="not_found",
    input=CaseInput(
        path_params={"todo_id": "todo_missing"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectError(status=404),
)
def list_todo_events_not_found():
    """Event reads require an existing Todo."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
    scenario="projection_ok",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(
        world,
        status=TodoStatus.PENDING_ACCEPTANCE,
        context_id="context_todo_1",
        seed_context=True,
        seed_interaction="Please edit section 2",
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [{"event_type": "user_interaction.posted"}],
        },
    ),
)
def list_todo_interactions_ok():
    """Interaction reads contain the prior Human event."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
    scenario="not_found",
    input=CaseInput(
        path_params={"todo_id": "todo_missing"},
        query_params=QUERY,
        headers=_principal_headers(),
    ),
    seed=lambda world: _bind_todo_world(world),
    expect=ExpectError(status=404),
)
def list_todo_interactions_not_found():
    """Interaction reads require an existing Todo."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
    scenario="pending_acceptance",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params=QUERY,
        headers=_principal_headers(),
        json_body={"message": "Please edit section 2"},
    ),
    seed=lambda world: _bind_todo_world(
        world,
        status=TodoStatus.PENDING_ACCEPTANCE,
        context_id="context_todo_1",
        seed_context=True,
    ),
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"event_type": "user_interaction.posted"},
        },
    ),
)
def create_todo_interaction_ok():
    """A pending Todo accepts one Human interaction in B."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
    scenario="pending_conflict",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params=QUERY,
        headers=_principal_headers(),
        json_body={"message": "Too early"},
    ),
    seed=lambda world: _bind_todo_world(
        world, context_id="context_todo_1", seed_context=True
    ),
    expect=ExpectError(status=409),
)
def create_todo_interaction_conflict():
    """A pending Todo cannot accept post-execution feedback."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/acceptance",
    scenario="approve_pending",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params=QUERY,
        headers=_principal_headers(),
        json_body={
            "decision_id": "decision_1",
            "verdict": "approved",
            "message": "Looks good",
        },
    ),
    seed=lambda world: _bind_todo_world(
        world,
        status=TodoStatus.PENDING_ACCEPTANCE,
        context_id="context_todo_1",
        seed_context=True,
    ),
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {"status": "completed"},
        },
    ),
)
def accept_todo_ok():
    """Approving a pending Todo completes the A-owned product state."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/acceptance",
    scenario="pending_conflict",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params=QUERY,
        headers=_principal_headers(),
        json_body={"decision_id": "decision_1", "verdict": "approved"},
    ),
    seed=lambda world: _bind_todo_world(
        world, context_id="context_todo_1", seed_context=True
    ),
    expect=ExpectError(status=409),
)
def accept_todo_conflict():
    """A pending Todo cannot be accepted before B reports completion."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts",
    scenario="list_persisted_artifacts",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params=QUERY,
        headers=_principal_headers(),
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [
                {
                    "artifact_id": "todoartifact_1",
                    "todo_execution_id": "todoexec_1",
                    "kind": "file",
                }
            ],
        },
    ),
)
def list_todo_artifacts_ok():
    """The authenticated Human can list persisted Bot artifacts."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=403),
)
def list_todo_artifacts_forbidden():
    """Artifact listing remains scoped to the authenticated Human."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    scenario="download_file",
    input=CaseInput(
        path_params={"todo_id": "todo_1", "artifact_id": "todoartifact_1"},
        query_params={**QUERY, "disposition": "inline"},
        headers=_principal_headers(),
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(status=200),
)
def read_todo_artifact_content_ok():
    """The authenticated Human can read file bytes through the Backend."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": "todo_1", "artifact_id": "todoartifact_1"},
        query_params={"user_id": "someone-else"},
        headers=_principal_headers(),
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=403),
)
def read_todo_artifact_content_forbidden():
    """Artifact bytes are not exposed outside the authenticated Human scope."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/artifacts",
    scenario="agent_list_artifacts",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"todo_execution_id": "todoexec_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": [
                {
                    "artifact_id": "todoartifact_1",
                    "todo_execution_id": "todoexec_1",
                    "kind": "file",
                }
            ],
        },
    ),
)
def agent_list_todo_artifacts_ok():
    """The active Agent can list artifacts without a browser principal."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/source",
    scenario="agent_read_source",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"todo_execution_id": "todoexec_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "source_type": "dima",
                "source_import_mode": "manual",
                "source_url": "https://dima.example.invalid/work-items/dima-task-1",
            },
        },
    ),
)
def agent_read_todo_source_ok():
    """The active Agent can read the Todo source without a browser principal."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/source",
    scenario="missing_execution_token",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        query_params={"todo_execution_id": "todoexec_1"},
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=422),
)
def agent_read_todo_source_requires_execution_token():
    """Source metadata cannot be read without the active execution credential."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    scenario="agent_download_file",
    input=CaseInput(
        path_params={"todo_id": "todo_1", "artifact_id": "todoartifact_1"},
        query_params={"todo_execution_id": "todoexec_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(status=200),
)
def agent_read_todo_artifact_content_ok():
    """The active Agent can read artifact bytes without a browser principal."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/report",
    scenario="report_text_artifact",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        json_body={
            "todo_execution_id": "todoexec_1",
            "artifact_name": "Result",
            "kind": "text",
            "content": {"text": "done"},
            "is_final_artifact": True,
        },
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "artifact_id": "todoartifact_1",
                "todo_execution_id": "todoexec_1",
            },
        },
    ),
)
def report_todo_artifact_ok():
    """The active Bot generation reports a non-file artifact."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/report",
    scenario="conflicting_execution_ids",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        json_body={
            "todo_execution_id": "todoexec_1",
            "execution_id": "todoexec_old",
            "artifact_name": "Result",
            "kind": "text",
            "content": {"text": "done"},
        },
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=422),
)
def report_todo_artifact_rejects_conflicting_ids():
    """The compatibility alias cannot select another execution generation."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/complete",
    scenario="complete_execution",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        json_body={"todo_execution_id": "todoexec_1"},
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "accepted": True,
                "todo_id": "todo_1",
                "todo_execution_id": "todoexec_1",
            },
        },
    ),
)
def complete_todo_execution_ok():
    """The active Bot generation can report that its work is complete."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/complete",
    scenario="conflicting_execution_ids",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        json_body={
            "todo_execution_id": "todoexec_1",
            "execution_id": "todoexec_old",
        },
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=422),
)
def complete_todo_execution_rejects_conflicting_ids():
    """The compatibility alias cannot complete another generation."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/artifacts/object-file",
    scenario="upload_file_artifact",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        form_data={
            "todo_execution_id": "todoexec_1",
            "artifact_name": "Result",
            "is_final_artifact": "true",
        },
        files=[("file", ("report.txt", b"report"))],
    ),
    seed=_bind_artifact_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "artifact_id": "todoartifact_1",
                "todo_execution_id": "todoexec_1",
                "kind": "file",
            },
        },
    ),
)
def upload_todo_artifact_file_ok():
    """The active Bot generation uploads one object-backed file artifact."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/{todo_id}/artifacts/object-file",
    scenario="missing_execution_id",
    input=CaseInput(
        path_params={"todo_id": "todo_1"},
        headers={"X-Todo-Execution-Token": "todo-token"},
        form_data={"artifact_name": "Result"},
        files=[("file", ("report.txt", b"report"))],
    ),
    seed=_bind_artifact_world,
    expect=ExpectError(status=422),
)
def upload_todo_artifact_file_requires_execution_id():
    """A file upload cannot be accepted without an execution generation."""


class _FixedTodoUsageStats:
    """Deterministic usage service for the endpoint coverage contract."""

    def record_event(self, **kwargs: Any) -> TodoUsageEventRecord:
        return TodoUsageEventRecord(
            event_id="todouse_endpoint_1",
            action=kwargs["action"],
            space_id=kwargs["space_id"],
            user_id=kwargs["user_id"],
            event_date=date(2026, 12, 21),
            todo_id=kwargs.get("todo_id"),
        )

    def query(self, **_kwargs: Any) -> TodoUsageQueryResult:
        return TodoUsageQueryResult(
            buckets=(
                TodoUsageStat(
                    pv=2,
                    uv=1,
                    event_date=date(2026, 12, 21),
                    action=TodoUsageAction.LIST_VIEW,
                ),
            ),
            total_pv=2,
            total_uv=1,
        )


def _bind_usage_world(world) -> None:
    _enable_public_auth(world)
    world.injector.binder.bind(
        TodoUsageStatsServiceProtocol,
        to=_FixedTodoUsageStats(),
        scope=singleton,
    )


_USAGE_EVENT_BODY = {
    "action": "list_view",
    "space_id": _SPACE_ID,
    "client_event_id": "client_endpoint_1",
}


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/usage-events",
    scenario="record_list_view",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body=_USAGE_EVENT_BODY,
    ),
    seed=_bind_usage_world,
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {
                "event_id": "todouse_endpoint_1",
                "action": "list_view",
                "space_id": _SPACE_ID,
            },
        },
    ),
)
def record_public_usage_event_ok():
    """A verified Human records one explicit Todo usage action."""


@endpoint_test(
    method="POST",
    path="/openapi/v1/collaboration/tasks/todos/usage-events",
    scenario="invalid_action",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers=_principal_headers(),
        json_body={"action": "unknown_action", "space_id": _SPACE_ID},
    ),
    seed=_bind_usage_world,
    expect=ExpectError(status=422),
)
def record_public_usage_event_invalid_action():
    """Unknown usage actions are rejected at the public schema boundary."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/usage-stats",
    scenario="grouped_stats",
    input=CaseInput(
        query_params={
            "user_id": _USER_ID,
            "date_from": "2026-12-21",
            "date_to": "2026-12-21",
            "group_by": "action,date",
        },
        headers=_principal_headers(),
    ),
    seed=_bind_usage_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "group_by": ["date", "action"],
                "totals": {"pv": 2, "uv": 1},
                "buckets": [
                    {
                        "date": "2026-12-21",
                        "action": "list_view",
                        "pv": 2,
                        "uv": 1,
                    }
                ],
            },
        },
    ),
)
def get_public_usage_stats_ok():
    """Out-of-order group_by is normalized and decoded into the right fields."""


@endpoint_test(
    method="GET",
    path="/openapi/v1/collaboration/tasks/todos/usage-stats",
    scenario="invalid_group_by",
    input=CaseInput(
        query_params={
            "user_id": _USER_ID,
            "date_from": "2026-12-21",
            "date_to": "2026-12-21",
            "group_by": "user",
        },
        headers=_principal_headers(),
    ),
    seed=_bind_usage_world,
    expect=ExpectError(status=400),
)
def get_public_usage_stats_invalid_group_by():
    """An unsupported group_by dimension is a 400 validation error, not a 500."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/usage-events",
    scenario="record_list_view",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers={"x-user-id": _USER_ID},
        json_body=_USAGE_EVENT_BODY,
    ),
    seed=_bind_usage_world,
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {
                "event_id": "todouse_endpoint_1",
                "action": "list_view",
                "space_id": _SPACE_ID,
            },
        },
    ),
)
def record_internal_usage_event_ok():
    """The authenticated browser mirror records the same usage action."""


@endpoint_test(
    method="POST",
    path="/api/v1/collaboration/tasks/todos/usage-events",
    scenario="invalid_action",
    input=CaseInput(
        query_params={"user_id": _USER_ID},
        headers={"x-user-id": _USER_ID},
        json_body={"action": "unknown_action", "space_id": _SPACE_ID},
    ),
    seed=_bind_usage_world,
    expect=ExpectError(status=422),
)
def record_internal_usage_event_invalid_action():
    """The browser mirror rejects an unknown usage action with 422."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/usage-stats",
    scenario="grouped_stats",
    input=CaseInput(
        query_params={
            "user_id": _USER_ID,
            "date_from": "2026-12-21",
            "date_to": "2026-12-21",
            "group_by": "action,date",
        },
        headers={"x-user-id": _USER_ID},
    ),
    seed=_bind_usage_world,
    expect=ExpectSuccess(
        status=200,
        json_contains={
            "code": 200000,
            "data": {
                "group_by": ["date", "action"],
                "totals": {"pv": 2, "uv": 1},
                "buckets": [
                    {
                        "date": "2026-12-21",
                        "action": "list_view",
                        "pv": 2,
                        "uv": 1,
                    }
                ],
            },
        },
    ),
)
def get_internal_usage_stats_ok():
    """The browser mirror normalizes and decodes grouped usage stats."""


@endpoint_test(
    method="GET",
    path="/api/v1/collaboration/tasks/todos/usage-stats",
    scenario="invalid_group_by",
    input=CaseInput(
        query_params={
            "user_id": _USER_ID,
            "date_from": "2026-12-21",
            "date_to": "2026-12-21",
            "group_by": "user",
        },
        headers={"x-user-id": _USER_ID},
    ),
    seed=_bind_usage_world,
    expect=ExpectError(status=400),
)
def get_internal_usage_stats_invalid_group_by():
    """The browser mirror returns 400 for an unsupported group_by dimension."""
