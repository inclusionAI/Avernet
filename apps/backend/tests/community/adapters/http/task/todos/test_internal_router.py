"""Internal Todo routes mirror public contracts while using browser login auth."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

import jwt
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute, _IncludedRouter
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.openapi_v1.task.todos.auto_import_agent_router import (
    router as public_auto_import_agent_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.bot_team_router import (
    router as public_bot_team_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.router import (
    router as public_todo_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.state_sync_router import (
    router as public_todo_state_sync_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.template_capability_router import (
    router as public_template_capability_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.user_action_event_router import (
    router as public_user_action_event_router,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.template_router import (
    router as public_template_router,
)
from agentclaw.community.adapters.http.task.router import router as task_router
from agentclaw.community.adapters.http.task.todos.artifact_routes import (
    router as artifact_router,
)
from agentclaw.community.adapters.http.task.todos.internal_router import router
from agentclaw.community.api.task.todo_stage_service import TodoStageServiceProtocol
from agentclaw.community.api.task.todo_template_capability_service import (
    TodoTemplateCapabilityServiceProtocol,
)
from agentclaw.community.api.task.todo_product_creation_service import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.api.task.todo_follower_service import (
    TodoFollowerServiceProtocol,
)
from agentclaw.community.api.task.todo_service import TodoServiceProtocol
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError
from agentclaw.community.core.spaces.models import SpaceRecord, SpaceType
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.follower_models import TodoFollowerState
from agentclaw.community.core.task.todos.models import TodoPage, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import (
    EnsureProductColletResult,
    TodoDimaImportResult,
    TodoDimaImportStatus,
    TodoExecutorKind,
    TodoExecutorSelection,
    TodoOwnerInput,
    TodoProductColletStatus,
)
from agentclaw.community.core.task.todos.services.todo_template_capability_service import (
    TodoTemplateCapabilityService,
)
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
    reset_principal_verifier_config_cache,
)

_PUBLIC_PREFIX = "/openapi/v1/collaboration/tasks"
_INTERNAL_PREFIX = "/api/v1/collaboration/tasks"
_PUBLIC_ROUTERS = (
    public_template_capability_router,
    public_template_router,
    public_bot_team_router,
    public_auto_import_agent_router,
    public_todo_router,
    public_todo_state_sync_router,
    public_user_action_event_router,
)
_EXECUTION_CREDENTIAL_READS = {
    (
        "/api/v1/collaboration/tasks/todos/{todo_id}/source",
        frozenset({"GET"}),
    ),
    (
        "/api/v1/collaboration/tasks/todos/{todo_id}/artifacts",
        frozenset({"GET"}),
    ),
    (
        "/api/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
        frozenset({"GET"}),
    ),
}
_NOW = datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc)
_AGENT_USER = "149844"
_PRINCIPAL_KEY = "todo-internal-route-shared-secret-32-bytes"


class _Secret:
    secret_user = "gateway"

    def __init__(self, value: str) -> None:
        self.secret_value = value


class _Resolver:
    def get_secret(self, _secret_name: str) -> _Secret:
        return _Secret(_PRINCIPAL_KEY)


@pytest.fixture(autouse=True)
def _principal_verifier():
    init_principal_verifier_config(
        _Resolver(), "todo_internal_signing_key", strict=False
    )
    yield
    reset_principal_verifier_config_cache()


def _agent_principal_token(user_id: str = _AGENT_USER) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": "gateway",
            "aud": "backend",
            "iat": now,
            "exp": now + 60,
            "principals": [
                {
                    "type": "user",
                    "subject": {
                        "id": user_id,
                        "username": "agent@example.test",
                        "display_name": "Agent",
                    },
                }
            ],
        },
        _PRINCIPAL_KEY,
        algorithm="HS256",
    )


def _todo() -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=107,
        title="测试",
        description="111111",
        bot_id="20261103_wcapfdkz",
        bot_name="Coding Bot",
        status=TodoStatus.PENDING,
        collab_context_id=None,
        created_by="149844",
        created_at=_NOW,
        updated_at=_NOW,
        owner_id="149844",
        owner_name="持续",
    )


class _LegacyTodoServiceMustNotCreate:
    def create_todo(self, **_kwargs: Any) -> TodoRecord:
        raise AssertionError("product payload must not use legacy Todo creation")


class _RecordingProductCreationService:
    def __init__(self) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.import_calls: list[dict[str, Any]] = []

    def create_todo(self, **kwargs: Any) -> TodoRecord:
        self.create_calls.append(kwargs)
        return _todo()

    async def ensure_product_collet(self, **_kwargs: Any) -> EnsureProductColletResult:
        return EnsureProductColletResult(
            status=TodoProductColletStatus.NOT_APPLICABLE,
            todo=_todo(),
        )

    async def import_dima_todos(
        self, **kwargs: Any
    ) -> tuple[TodoDimaImportResult, ...]:
        self.import_calls.append(kwargs)
        return (
            TodoDimaImportResult(
                source_work_item_id="2026112400120935582",
                status=TodoDimaImportStatus.IMPORTED,
                todo_id="todo_1",
                product_runtime_status=TodoProductColletStatus.NOT_APPLICABLE,
            ),
        )


def _routes(source) -> list[APIRoute]:
    return [route for route in source.routes if isinstance(route, APIRoute)]


def _ordered_routes(routes, prefix: str = ""):
    for route in routes:
        if isinstance(route, _IncludedRouter):
            nested_prefix = prefix + route.include_context.prefix
            yield from _ordered_routes(route.original_router.routes, nested_prefix)
            yield from _ordered_routes(
                route.original_router._low_priority_routes, nested_prefix
            )
        elif isinstance(route, APIRoute):
            yield prefix + route.path, route


def test_internal_routes_have_method_and_path_parity_with_public_todo_routes():
    expected = {
        (
            _INTERNAL_PREFIX + route.path.removeprefix(_PUBLIC_PREFIX),
            frozenset(route.methods or ()),
        )
        for source in _PUBLIC_ROUTERS
        for route in _routes(source)
    } - _EXECUTION_CREDENTIAL_READS
    actual = {
        (_INTERNAL_PREFIX + route.path, frozenset(route.methods or ()))
        for route in _routes(router)
        if route.path not in {"/spaces/{space_id}/members", "/bots"}
    }

    assert actual == expected
    assert (
        "/api/v1/collaboration/tasks/bot-teams",
        frozenset({"POST"}),
    ) in actual


def test_execution_credential_artifact_reads_are_not_login_mirrors():
    login_mirror_routes = {
        (_INTERNAL_PREFIX + route.path, frozenset(route.methods or ()))
        for route in _routes(router)
    }
    artifact_routes = {
        (route.path, frozenset(route.methods or ()))
        for route in _routes(artifact_router)
    }

    assert _EXECUTION_CREDENTIAL_READS.isdisjoint(login_mirror_routes)
    assert _EXECUTION_CREDENTIAL_READS <= artifact_routes


def test_internal_support_routes_cover_todo_dependencies_outside_task_openapi():
    actual = {
        (_INTERNAL_PREFIX + route.path, frozenset(route.methods or ()))
        for route in _routes(router)
    }

    assert (
        "/api/v1/collaboration/tasks/spaces/{space_id}/members",
        frozenset({"GET"}),
    ) in actual
    assert (
        "/api/v1/collaboration/tasks/bots",
        frozenset({"GET"}),
    ) in actual


def test_internal_todo_routes_are_registered_before_generic_task_id_read():
    ordered = list(_ordered_routes(task_router.routes))
    route_positions = {
        (path, frozenset(route.methods or ())): index
        for index, (path, route) in enumerate(ordered)
    }
    exact_key = (
        "/api/v1/collaboration/tasks/bot-teams",
        frozenset({"GET"}),
    )
    generic_key = (
        "/api/v1/collaboration/tasks/{task_id}",
        frozenset({"GET"}),
    )

    assert exact_key in route_positions
    assert generic_key in route_positions
    assert route_positions[exact_key] < route_positions[generic_key]


class _BotRepository:
    def __init__(self, bots: list[dict[str, Any]] | None = None) -> None:
        self.bots = bots or []

    def list_live_by_bot_id(self, bot_id: str) -> list[dict[str, Any]]:
        return [bot for bot in self.bots if bot.get("bot_id") == bot_id]


class _TodoRepository:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo

    def get_todo(self, *, todo_id: str) -> TodoRecord:
        assert todo_id == self.todo.todo_id
        return self.todo


class _SpaceAccess:
    def __init__(
        self,
        *,
        owner_id: str = _AGENT_USER,
        member_ids: set[str] | None = None,
    ) -> None:
        self.space = SpaceRecord(
            id=107,
            space_code="team-107",
            space_type=SpaceType.TEAM,
            name="测试空间",
            personal_owner_id=None,
            sc_team_id=None,
            env="test",
            created_by=owner_id,
            updated_by=owner_id,
            gmt_created=_NOW,
            gmt_modified=_NOW,
        )
        self.members: list[tuple[int, str]] = []
        self.member_ids = {owner_id} if member_ids is None else set(member_ids)

    def require_space(self, *, space_id: int, env: str | None = None) -> SpaceRecord:
        assert space_id == self.space.id
        return self.space

    def require_space_member(
        self, *, space_id: int, user_id: str, env: str | None = None
    ) -> tuple[SpaceRecord, object]:
        assert space_id == self.space.id
        self.members.append((space_id, user_id))
        if user_id not in self.member_ids:
            raise SpaceAccessDeniedError("space membership required")
        return self.space, object()


class _TodoReadService:
    def __init__(self, *, todo: TodoRecord) -> None:
        self.todo = todo
        self.calls: dict[str, list[dict[str, Any]]] = {"list_todos": [], "get_todo": []}

    def list_todos(self, **kwargs: Any) -> TodoPage:
        self.calls["list_todos"].append(kwargs)
        return TodoPage(total=1, items=(self.todo,))

    def get_todo(self, **kwargs: Any) -> TodoRecord:
        self.calls["get_todo"].append(kwargs)
        return self.todo


class _FollowerReadService:
    def get_follower_state(self, **kwargs: Any) -> TodoFollowerState:
        return TodoFollowerState(
            todo_id=kwargs["todo_id"],
            user_id=kwargs["actor_id"],
            is_following=False,
            is_owner=True,
            is_related=True,
            follower_count=0,
        )


class _TodoStageReadService:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def can_cancel(self, **kwargs: Any) -> bool:
        self.calls.append(kwargs)
        return True


def _agent_todo() -> TodoRecord:
    todo = _todo()
    return todo.__class__(
        **{
            **todo.__dict__,
            "source_type": "dima",
            "source_import_mode": "automatic",
            "source_url": "https://dima.example.invalid/work-items/123",
        }
    )


def _agent_todo_read_app(
    todo: TodoRecord,
    *,
    todo_service: _TodoReadService,
    stage_service: _TodoStageReadService,
    bot_repository: _BotRepository | None = None,
    space_access: _SpaceAccess | None = None,
    todo_repository: _TodoRepository | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(router, prefix=_INTERNAL_PREFIX)
    injector = Injector()
    injector.binder.bind(TodoServiceProtocol, to=todo_service)
    injector.binder.bind(TodoStageServiceProtocol, to=stage_service)
    injector.binder.bind(BotRepository, to=bot_repository or _BotRepository())
    injector.binder.bind(SpaceAccessServiceProtocol, to=space_access or _SpaceAccess())
    injector.binder.bind(TodoFollowerServiceProtocol, to=_FollowerReadService())
    injector.binder.bind(
        TodoRepositoryProtocol, to=todo_repository or _TodoRepository(todo)
    )
    attach_injector(app, injector)
    return app


def _bot_viewer() -> dict[str, Any]:
    return {
        "bot_id": _todo().bot_id,
        "owner_id": _AGENT_USER,
        "space_id": 107,
        "bot_name": "Coding Bot",
    }


def test_internal_todo_list_read_accepts_bot_viewer_without_cookie_or_jwt():
    todo = _agent_todo()
    todo_service = _TodoReadService(todo=todo)
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=todo,
        todo_service=todo_service,
        stage_service=stage_service,
        bot_repository=_BotRepository([_bot_viewer()]),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={
                "space_id": 107,
                "viewer_author_type": "BOT",
                "viewer_author_id": _todo().bot_id,
            },
        )

    assert response.status_code == 200, response.text
    assert todo_service.calls["list_todos"][0]["actor_id"] == _AGENT_USER


def test_internal_todo_detail_read_accepts_bot_viewer_without_cookie_or_jwt():
    todo = _agent_todo()
    todo_service = _TodoReadService(todo=todo)
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=todo,
        todo_service=todo_service,
        stage_service=stage_service,
        bot_repository=_BotRepository([_bot_viewer()]),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1",
            params={
                "viewer_author_type": "BOT",
                "viewer_author_id": _todo().bot_id,
            },
        )

    assert response.status_code == 200, response.text
    assert todo_service.calls["get_todo"][0]["actor_id"] == _AGENT_USER
    assert stage_service.calls[0]["actor_id"] == _AGENT_USER


def test_internal_todo_bot_viewer_requires_bot_id():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={"space_id": 107, "viewer_author_type": "BOT"},
        )

    assert response.status_code == 422, response.text
    assert todo_service.calls["list_todos"] == []


def test_internal_todo_bot_viewer_allows_bot_outside_space_when_owner_is_member():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
        bot_repository=_BotRepository(
            [
                {
                    **_bot_viewer(),
                    "space_id": 999,
                }
            ]
        ),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={
                "space_id": 107,
                "viewer_author_type": "BOT",
                "viewer_author_id": _todo().bot_id,
            },
        )

    assert response.status_code == 200, response.text
    assert todo_service.calls["list_todos"][0]["actor_id"] == _AGENT_USER


def test_internal_todo_bot_viewer_rejects_when_owner_is_not_space_member():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    bot = {
        **_bot_viewer(),
        "owner_id": "not-a-space-member",
        "space_id": 999,
    }
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
        bot_repository=_BotRepository([bot]),
        space_access=_SpaceAccess(member_ids={_AGENT_USER}),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={
                "space_id": 107,
                "viewer_author_type": "BOT",
                "viewer_author_id": _todo().bot_id,
            },
        )

    assert response.status_code == 403, response.text
    assert todo_service.calls["list_todos"] == []


def test_internal_todo_list_read_uses_agent_principal_without_browser_login():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={"user_id": _AGENT_USER, "space_id": 107},
            headers={"X-Avernet-Principal": _agent_principal_token()},
        )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["items"][0]["source_url"] == (
        "https://dima.example.invalid/work-items/123"
    )
    assert todo_service.calls["list_todos"][0]["actor_id"] == _AGENT_USER
    assert stage_service.calls == []


def test_internal_todo_detail_read_uses_agent_principal_without_browser_login():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1",
            params={"user_id": _AGENT_USER},
            headers={"X-Avernet-Principal": _agent_principal_token()},
        )

    assert response.status_code == 200, response.text
    assert response.json()["data"]["source_url"] == (
        "https://dima.example.invalid/work-items/123"
    )
    assert todo_service.calls["get_todo"][0]["actor_id"] == _AGENT_USER
    assert stage_service.calls[0]["todo_id"] == "todo_1"


def test_internal_todo_agent_principal_read_rejects_missing_principal_without_login():
    todo_service = _TodoReadService(todo=_agent_todo())
    stage_service = _TodoStageReadService()
    app = _agent_todo_read_app(
        todo=_agent_todo(),
        todo_service=todo_service,
        stage_service=stage_service,
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos/todo_1",
            params={"user_id": _AGENT_USER},
        )

    assert response.status_code == 401
    assert todo_service.calls["get_todo"] == []
    assert stage_service.calls == []


def test_internal_capability_route_uses_login_identity_without_public_header():
    app = FastAPI()
    app.include_router(router, prefix=_INTERNAL_PREFIX)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id="provider-id",
        staffId="149844",
        operatorName="owner",
    )
    injector = Injector()
    injector.binder.bind(
        TodoTemplateCapabilityServiceProtocol,
        to=TodoTemplateCapabilityService(),
    )
    attach_injector(app, injector)

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todo-template-capabilities",
            params={"user_id": "149844"},
        )

    assert response.status_code == 200
    assert response.json()["data"]["supported_schema_versions"] == ["1.0"]


def _product_app(
    product_service: _RecordingProductCreationService,
) -> FastAPI:
    app = FastAPI()
    app.include_router(router, prefix=_INTERNAL_PREFIX)
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id="provider-id",
        staffId="149844",
        operatorName="持续",
    )
    injector = Injector()
    injector.binder.bind(
        TodoServiceProtocol,
        to=_LegacyTodoServiceMustNotCreate(),
    )
    injector.binder.bind(
        TodoProductCreationServiceProtocol,
        to=product_service,
    )
    attach_injector(app, injector)
    return app


def test_internal_create_todo_preserves_product_executor_payload():
    product_service = _RecordingProductCreationService()
    app = _product_app(product_service)

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/collaboration/tasks/todos",
            params={"user_id": "149844"},
            json={
                "space_id": 107,
                "title": "测试",
                "description": "111111",
                "executor": {"type": "bot", "id": "20261103_wcapfdkz"},
                "owner": {"user_id": "149844", "user_name": "持续"},
            },
        )

    assert response.status_code == 201, response.text
    assert product_service.create_calls == [
        {
            "space_id": 107,
            "actor_id": "149844",
            "title": "测试",
            "description": "111111",
            "executor": TodoExecutorSelection(
                type=TodoExecutorKind.BOT,
                id="20261103_wcapfdkz",
            ),
            "owner": TodoOwnerInput(user_id="149844", user_name="持续"),
        }
    ]


def test_internal_dima_import_preserves_product_executor_payload():
    product_service = _RecordingProductCreationService()
    app = _product_app(product_service)

    with TestClient(app) as client:
        response = client.post(
            "/api/v1/collaboration/tasks/todos/products/dima-imports",
            params={"user_id": "149844"},
            json={
                "space_id": 107,
                "executor": {"type": "bot", "id": "20261103_wcapfdkz"},
                "owner": {"user_id": "149844", "user_name": "持续"},
                "items": [
                    {
                        "title": "测试",
                        "description": "111111",
                        "source": {
                            "type": "dima",
                            "container_id": "P1",
                            "item_id": "2026112400120935582",
                        },
                    }
                ],
            },
        )

    assert response.status_code == 201, response.text
    assert len(product_service.import_calls) == 1
    assert product_service.import_calls[0]["executor"] == TodoExecutorSelection(
        type=TodoExecutorKind.BOT,
        id="20261103_wcapfdkz",
    )


def test_internal_todo_list_passes_related_user_id_through():
    todo = _agent_todo()
    todo_service = _TodoReadService(todo=todo)
    app = _agent_todo_read_app(
        todo=todo,
        todo_service=todo_service,
        stage_service=_TodoStageReadService(),
        bot_repository=_BotRepository([_bot_viewer()]),
    )

    with TestClient(app) as client:
        response = client.get(
            "/api/v1/collaboration/tasks/todos",
            params={
                "space_id": 107,
                "viewer_author_type": "BOT",
                "viewer_author_id": _todo().bot_id,
                "related_user_id": "human-9",
            },
        )

    assert response.status_code == 200, response.text
    call = todo_service.calls["list_todos"][0]
    assert call["related_user_id"] == "human-9"
    assert call["owner_id"] is None
