"""Per-endpoint coverage for the Todo product, progress, and interaction surface."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from injector import singleton

from agentclaw.community.api.task.todo_auto_import_service import (
    TodoAutoImportServiceProtocol,
)
from agentclaw.community.api.task.todo_bot_team_service import (
    TodoBotTeamServiceProtocol,
)
from agentclaw.community.api.task.todo_product_creation_service import (
    TodoProductCreationServiceProtocol,
)
from agentclaw.community.api.task.todo_product_interaction_service import (
    TodoProductInteractionServiceProtocol,
)
from agentclaw.community.api.task.todo_product_progress_service import (
    TodoProductProgressServiceProtocol,
)
from agentclaw.community.core.task.todos.bot_team_models import (
    BotTeamDetail,
    BotTeamNode,
    BotTeamPage,
    BotTeamRecord,
    BotTeamRevisionRecord,
    BotTeamStatus,
)
from agentclaw.community.core.task.todos.models import TodoStatus
from agentclaw.community.core.task.todos.product_creation_models import (
    TodoDimaImportResult,
    TodoDimaImportStatus,
    TodoProductColletStatus,
    TodoRuntimeKind,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
    TodoProductInteractionResponse,
)
from agentclaw.community.core.task.todos.progress_models import (
    TodoProgress,
    TodoProgressStageStatus,
    TodoStageProgress,
)
from tests.community.endpoints.todo_endpoint_support import (
    SPACE_ID,
    TODO_ID,
    USER_ID,
    enable_public_auth,
    principal_headers,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_BASE = "/openapi/v1/collaboration/tasks"
_HEADERS = principal_headers()
_NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
_PROTOCOL_ID = "todo_protocol_1"


def _definition() -> tuple[BotTeamNode, ...]:
    return (
        BotTeamNode(
            code="development",
            name="Development",
            bot_ids=("bot_development",),
            approval_required=False,
            completion_gate="The implementation commit is submitted.",
        ),
    )


def _bot_team() -> BotTeamRecord:
    return BotTeamRecord(
        bot_team_id="todo_team_1",
        space_id=SPACE_ID,
        name="Delivery team",
        description="Run the Todo delivery workflow.",
        status=BotTeamStatus.ACTIVE,
        published_revision_id="todo_team_rev_1",
        created_by=USER_ID,
        updated_by=USER_ID,
        created_at=_NOW,
        updated_at=_NOW,
    )


def _revision() -> BotTeamRevisionRecord:
    return BotTeamRevisionRecord(
        bot_team_revision_id="todo_team_rev_1",
        bot_team_id="todo_team_1",
        revision_no=1,
        name="Delivery team",
        description="Run the Todo delivery workflow.",
        nodes=_definition(),
        definition_hash="a" * 64,
        created_by=USER_ID,
        published_by=USER_ID,
        published_at=_NOW,
        created_at=_NOW,
        updated_at=_NOW,
        product_profile_id=1001,
    )


def _detail() -> BotTeamDetail:
    return BotTeamDetail(bot_team=_bot_team(), revisions=(_revision(),))


class _FixedBotTeams:
    async def create_bot_team(self, **_kwargs: Any) -> BotTeamDetail:
        return _detail()

    def list_bot_teams(self, **_kwargs: Any) -> BotTeamPage:
        return BotTeamPage(total=1, items=(_bot_team(),))

    def get_bot_team(self, **_kwargs: Any) -> BotTeamDetail:
        return _detail()

    async def update_bot_team(self, **_kwargs: Any) -> BotTeamDetail:
        return _detail()

    def archive_bot_team(self, **_kwargs: Any) -> BotTeamRecord:
        return _bot_team()


class _FixedProductCreation:
    async def import_dima_todos(self, **_kwargs: Any):
        return (
            TodoDimaImportResult(
                source_work_item_id="dima-task-1",
                status=TodoDimaImportStatus.IMPORTED,
                todo_id=TODO_ID,
                product_runtime_status=TodoProductColletStatus.READY,
            ),
        )


def _stage_progress() -> TodoStageProgress:
    return TodoStageProgress(
        stage_instance_id="todostage_1",
        code="development",
        name="Development",
        order=1,
        kind="bot",
        status=TodoProgressStageStatus.IN_PROGRESS,
        owner_user_id=USER_ID,
        owner_user_name=USER_ID,
        executor_subject_id="bot_development",
        executor_subject_name="Development Bot",
        summary="Implementing the requested change.",
        current_step="Implementing the requested change.",
    )


class _FixedProgress:
    async def get_progress(self, **_kwargs: Any) -> TodoProgress:
        return TodoProgress(
            todo_id=TODO_ID,
            status=TodoStatus.IN_PROGRESS,
            runtime_kind=TodoRuntimeKind.PRODUCT_COLLET,
            runtime_unavailable=False,
            runtime_error_code=None,
            stages=(_stage_progress(),),
        )


def _interaction(
    state: TodoProductInteractionDeliveryState = TodoProductInteractionDeliveryState.SUCCEEDED,
) -> TodoProductInteraction:
    return TodoProductInteraction(
        interaction_id=_PROTOCOL_ID,
        todo_id=TODO_ID,
        kind=TodoProductInteractionKind.HUMAN_MESSAGE,
        actor_id=USER_ID,
        actor_name=USER_ID,
        request_message="请继续处理当前待办。",
        delivery_state=state,
        product_collet_id=1001,
        created_at=_NOW.isoformat(),
        updated_at=_NOW.isoformat(),
        response=TodoProductInteractionResponse(
            type="DO_NOTHING",
            message="The intermediate result is ready.",
        ),
    )


class _FixedProductInteractions:
    async def list_interactions(self, **_kwargs: Any) -> TodoProductInteractionPage:
        return TodoProductInteractionPage(
            items=(_interaction(),),
            can_send=True,
            blocking_interaction_id=None,
        )

    async def send_interaction(self, **_kwargs: Any) -> TodoProductInteraction:
        return _interaction(TodoProductInteractionDeliveryState.SENDING)

    async def get_interaction(self, **_kwargs: Any) -> TodoProductInteraction:
        return _interaction()

    async def deliver_interaction(self, **_kwargs: Any) -> TodoProductInteraction:
        return _interaction()

    async def cancel_interaction(self, **_kwargs: Any) -> TodoProductInteraction:
        return _interaction()


def _bind_product_world(world: Any) -> None:
    enable_public_auth(world)
    binder = world.injector.binder
    binder.bind(TodoBotTeamServiceProtocol, to=_FixedBotTeams(), scope=singleton)
    binder.bind(
        TodoProductCreationServiceProtocol,
        to=_FixedProductCreation(),
        scope=singleton,
    )
    binder.bind(TodoProductProgressServiceProtocol, to=_FixedProgress(), scope=singleton)
    binder.bind(
        TodoProductInteractionServiceProtocol,
        to=_FixedProductInteractions(),
        scope=singleton,
    )


def _bind_auto_import_world(world: Any) -> None:
    enable_public_auth(world)


_CREATE_TEAM_BODY = {
    "space_id": SPACE_ID,
    "name": "Delivery team",
    "description": "Run the Todo delivery workflow.",
    "nodes": [
        {
            "code": "development",
            "name": "Development",
            "bot_ids": ["bot_development"],
            "approval_required": False,
            "completion_gate": "The implementation commit is submitted.",
        }
    ],
}
_QUERY = {"user_id": USER_ID}
_WRONG_QUERY = {"user_id": "someone-else"}


@endpoint_test(
    method="POST",
    path=f"{_BASE}/bot-teams",
    scenario="create_team",
    input=CaseInput(query_params=_QUERY, headers=_HEADERS, json_body=_CREATE_TEAM_BODY),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {"bot_team": {"bot_team_id": "todo_team_1"}},
        },
    ),
)
def create_bot_team_ok():
    """A Space member creates one published Bot team revision."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/bot-teams",
    scenario="wrong_user",
    input=CaseInput(
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
        json_body=_CREATE_TEAM_BODY,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def create_bot_team_forbidden():
    """Bot team creation cannot select another Human's scope."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/bot-teams",
    scenario="list_teams",
    input=CaseInput(
        query_params={**_QUERY, "space_id": SPACE_ID},
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={"code": 200000, "data": {"total": 1}},
    ),
)
def list_bot_teams_ok():
    """The Todo UI lists the Space's active and archived Bot teams."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/bot-teams",
    scenario="wrong_user",
    input=CaseInput(
        query_params={**_WRONG_QUERY, "space_id": SPACE_ID},
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def list_bot_teams_forbidden():
    """Bot team listing remains scoped to the verified Human."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}",
    scenario="get_team",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={
            "code": 200000,
            "data": {"bot_team": {"bot_team_id": "todo_team_1"}},
        },
    ),
)
def get_bot_team_ok():
    """Todo creation reads a team's published revision."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def get_bot_team_forbidden():
    """Bot team detail rejects an impersonated user scope."""


@endpoint_test(
    method="PUT",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}",
    scenario="publish_revision",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={
            "name": "Delivery team",
            "description": "Run the Todo delivery workflow.",
            "nodes": _CREATE_TEAM_BODY["nodes"],
        },
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={
            "code": 200000,
            "data": {"revisions": [{"revision_no": 1}]},
        },
    ),
)
def update_bot_team_ok():
    """An update publishes a new immutable Bot team revision."""


@endpoint_test(
    method="PUT",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
        json_body={
            "name": "Delivery team",
            "description": "Run the Todo delivery workflow.",
            "nodes": _CREATE_TEAM_BODY["nodes"],
        },
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def update_bot_team_forbidden():
    """Bot team revision publication rejects an impersonated user scope."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}/archive",
    scenario="archive_team",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={"code": 200000, "data": {"bot_team_id": "todo_team_1"}},
    ),
)
def archive_bot_team_ok():
    """A retired Bot team remains available for historical Todos."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/bot-teams/{{bot_team_id}}/archive",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"bot_team_id": "todo_team_1"},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def archive_bot_team_forbidden():
    """Bot team archival rejects an impersonated user scope."""


_DIMA_BODY = {
    "space_id": SPACE_ID,
    "executor": {"type": "bot_team", "id": "todo_team_1", "revision_id": "todo_team_rev_1"},
    "owner": {"user_id": USER_ID, "user_name": USER_ID},
    "items": [
        {
            "title": "Dima task",
            "description": "Process this imported Dima task.",
            "source": {
                "type": "dima",
                "container_id": "dima-project-1",
                "item_id": "dima-task-1",
                "url": "https://dima.example/items/dima-task-1",
                "updated_at": _NOW.isoformat(),
                "metadata": {},
            },
        }
    ],
}


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/products/dima-imports",
    scenario="import_dima_items",
    input=CaseInput(query_params=_QUERY, headers=_HEADERS, json_body=_DIMA_BODY),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {
                "items": [
                    {
                        "source_work_item_id": "dima-task-1",
                        "status": "imported",
                        "todo_id": TODO_ID,
                    }
                ]
            },
        },
    ),
)
def import_dima_todos_ok():
    """Each imported Dima item returns an independent result."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/products/dima-imports",
    scenario="wrong_user",
    input=CaseInput(query_params=_WRONG_QUERY, headers=_HEADERS, json_body=_DIMA_BODY),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def import_dima_todos_forbidden():
    """Dima batch import cannot choose another Human's scope."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/{{todo_id}}/progress",
    scenario="read_progress",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={
            "code": 200000,
            "data": {"todo_id": TODO_ID, "runtime_kind": "product_collet"},
        },
    ),
)
def get_todo_progress_ok():
    """The Todo detail page reads one stage-first progress projection."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/{{todo_id}}/progress",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def get_todo_progress_forbidden():
    """Product progress reads reject an impersonated user scope."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions",
    scenario="list_interactions",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={
            "code": 200000,
            "data": {"can_send": True, "items": [{"interaction_id": _PROTOCOL_ID}]},
        },
    ),
)
def list_todo_product_interactions_ok():
    """The interaction list exposes the latest dialog state."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def list_todo_product_interactions_forbidden():
    """Product interaction reads reject an impersonated user scope."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions",
    scenario="send_interaction",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_QUERY,
        headers=_HEADERS,
        json_body={"message": "请继续处理当前待办。"},
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        status=201,
        json_contains={
            "code": 201000,
            "data": {
                "interaction_id": _PROTOCOL_ID,
                "delivery_state": "sending",
            },
        },
    ),
)
def create_todo_product_interaction_ok():
    """A Human message is persisted and delivered through one product call."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": TODO_ID},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
        json_body={"message": "请继续处理当前待办。"},
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def create_todo_product_interaction_forbidden():
    """Product interaction sends reject an impersonated user scope."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions/{{interaction_id}}/cancel",
    scenario="cancel_interaction",
    input=CaseInput(
        path_params={"todo_id": TODO_ID, "interaction_id": _PROTOCOL_ID},
        query_params=_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectSuccess(
        json_contains={
            "code": 200000,
            "data": {"interaction_id": _PROTOCOL_ID},
        },
    ),
)
def cancel_todo_product_interaction_ok():
    """A Human can request deterministic interruption of a Product interaction."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/{{todo_id}}/product-interactions/{{interaction_id}}/cancel",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"todo_id": TODO_ID, "interaction_id": _PROTOCOL_ID},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
    ),
    seed=_bind_product_world,
    expect=ExpectError(status=403),
)
def cancel_todo_product_interaction_forbidden():
    """Product interaction cancellation rejects an impersonated user scope."""


@endpoint_test(
    method="PATCH",
    path=f"{_BASE}/todos/sources/dima/auto-import-rules/{{rule_id}}",
    scenario="wrong_user",
    input=CaseInput(
        path_params={"rule_id": "rule_1"},
        query_params=_WRONG_QUERY,
        headers=_HEADERS,
        json_body={"status": "disabled"},
    ),
    seed=_bind_auto_import_world,
    expect=ExpectError(status=403),
)
def update_auto_import_rule_forbidden():
    """Rule updates reject an impersonated user scope before persistence."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/sources/dima/auto-import-rules/active",
    scenario="invalid_space",
    input=CaseInput(
        query_params={"space_id": 0},
        headers=principal_headers(app_only=True),
    ),
    seed=_bind_auto_import_world,
    expect=ExpectError(status=422),
)
def list_active_auto_import_rules_invalid_space():
    """The active-rule read rejects a non-positive Space identifier."""


@endpoint_test(
    method="GET",
    path=f"{_BASE}/todos/sources/dima/auto-import-rules/{{rule_id}}/progress",
    scenario="invalid_limit",
    input=CaseInput(
        path_params={"rule_id": "rule_1"},
        query_params={"limit": 0},
        headers=principal_headers(app_only=True),
    ),
    seed=_bind_auto_import_world,
    expect=ExpectError(status=422),
)
def list_auto_import_progress_invalid_limit():
    """Progress reads reject a zero limit before persistence is touched."""


@endpoint_test(
    method="POST",
    path=f"{_BASE}/todos/sources/dima/auto-import-rules/{{rule_id}}/checkpoints",
    scenario="invalid_checkpoint",
    input=CaseInput(
        path_params={"rule_id": "rule_1"},
        headers=principal_headers(app_only=True),
        json_body={
            "source_container_id": "",
            "source_item_id": "dima-task-1",
            "source_updated_at": _NOW.isoformat(),
            "status": "imported",
        },
    ),
    seed=_bind_auto_import_world,
    expect=ExpectError(status=422),
)
def record_auto_import_checkpoint_invalid_container():
    """An empty source container cannot advance a rule cursor."""
