"""Proxy creation is an explicit, mutually exclusive input mode."""

import pytest
from pydantic import ValidationError
from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    CreateTodoRequest,
)

BASE = {
    "space_id": 7,
    "title": "delegate",
    "description": "objective",
    "owner": {"user_id": "user", "user_name": "Owner"},
}


def test_platform_auto_accepts_no_executor():
    value = CreateTodoRequest(**BASE, mode="platform_auto")
    assert value.executor is None
    assert value.bot_id is None


@pytest.mark.parametrize(
    "extra",
    [
        {"executor": {"type": "bot_team", "id": "team", "revision_id": "v1"}},
        {"bot_id": "bot"},
        {"mode": "unknown"},
        {"owner": None},
    ],
)
def test_platform_auto_rejects_conflicting_executor_or_invalid_inputs(extra):
    with pytest.raises(ValidationError):
        CreateTodoRequest(**{**BASE, "mode": "platform_auto", **extra})


def test_manual_creation_still_requires_executor():
    with pytest.raises(ValidationError):
        CreateTodoRequest(**BASE)
    assert CreateTodoRequest(**BASE, bot_id="bot").mode == "manual"


@pytest.mark.asyncio
async def test_route_forwards_mode_without_fabricating_executor():
    from datetime import datetime, timezone
    from unittest.mock import Mock
    from fastapi import Request, Response
    from agentclaw.community.adapters.http.openapi_v1.task.todos.router import (
        create_todo,
    )
    from agentclaw.community.core.task.todos.product_creation_protocol import (
        TodoProductCreationServiceProtocol,
    )
    from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
    from agentclaw.community.core.task.todos.models import (
        TodoRecord,
        TodoStatus,
        TodoMode,
    )

    legacy = Mock(spec=TodoServiceProtocol)
    product = Mock(spec=TodoProductCreationServiceProtocol)
    now = datetime.now(timezone.utc)
    product.create_todo.return_value = TodoRecord(
        "todo-auto",
        7,
        "delegate",
        "objective",
        "",
        "平台代理",
        TodoStatus.NOT_STARTED,
        None,
        "user",
        now,
        now,
        mode=TodoMode.PLATFORM_AUTO,
    )
    result = await create_todo(
        body=CreateTodoRequest(**BASE, mode="platform_auto"),
        request=Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/openapi/v1/collaboration/tasks/todos",
                "headers": [],
            }
        ),
        response=Response(),
        principal={"user_id": "user"},
        user_id="user",
        service=legacy,
        product_service=product,
    )
    assert result.data.mode == "platform_auto"
    assert product.create_todo.call_args.kwargs["mode"] == "platform_auto"
    assert product.create_todo.call_args.kwargs["executor"] is None
    assert product.create_todo.call_args.kwargs["actor_id"] == "user"
    legacy.create_todo.assert_not_called()


def test_stage_payload_does_not_require_todo_mode():
    from datetime import datetime, timezone
    from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
        TodoStageResponse,
    )
    from agentclaw.community.core.task.todos.stage_models import (
        TodoStageRecord,
        TodoStageStatus,
    )

    now = datetime.now(timezone.utc)
    stage = TodoStageRecord(
        stage_instance_id="stage-1",
        todo_id="todo-1",
        template_version_id="v1",
        stage_key="implement",
        stage_order=1,
        stage_name="Implement",
        purpose="implement",
        stage_kind="bot",
        executor_binding_key=None,
        executor_subject_type="bot",
        executor_subject_id="bot-1",
        executor_subject_name="Bot",
        owner_binding_key=None,
        owner_user_id="human",
        owner_user_name="Owner",
        completion_gate_json="{}",
        status=TodoStageStatus.NOT_STARTED,
        collab_context_id=None,
        pending_action_kind=None,
        state_reason=None,
        requested_action=None,
        started_at=None,
        completed_at=None,
        created_at=now,
        updated_at=now,
    )
    assert TodoStageResponse.from_record(stage).todo_id == "todo-1"
