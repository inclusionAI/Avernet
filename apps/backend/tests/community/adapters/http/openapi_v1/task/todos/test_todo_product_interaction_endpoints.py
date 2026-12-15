from __future__ import annotations

import inspect
from typing import Any

import pytest

from agentclaw.community.adapters.http.openapi_v1.task.todos.product_interaction_schemas import (
    CreateTodoProductInteractionRequest,
    TodoProductInteractionTimelineEventSchema,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.router import (
    cancel_todo_product_interaction,
    create_todo_product_interaction,
    list_todo_product_interactions,
)
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
    TodoProductInteractionResponse,
    TodoProductInteractionTimeline,
    TodoProductInteractionTimelineEvent,
    TodoProductInteractionTimelineEventType,
)
from agentclaw.community.core.gateway_principal import (
    GatewayUser,
    UserPrincipal,
    VerifiedCaller,
)


def _request() -> Any:
    from fastapi import Request

    request = Request(
        scope={
            "type": "http",
            "method": "GET",
            "path": "/openapi/v1/collaboration/tasks/todos/todo_1/product-interactions",
        }
    )
    request.state.trace_id = "trace-todo"
    return request


def _interaction(
    interaction_id: str = "int_1",
    delivery_state: TodoProductInteractionDeliveryState = (
        TodoProductInteractionDeliveryState.SUCCEEDED
    ),
    kind: TodoProductInteractionKind = TodoProductInteractionKind.HUMAN_MESSAGE,
    target: str | None = None,
) -> TodoProductInteraction:
    return TodoProductInteraction(
        interaction_id=interaction_id,
        client_request_id="client-request-1",
        todo_id="todo_1",
        kind=kind,
        actor_id="human_1",
        actor_name="Human One",
        request_message="请重新执行",
        delivery_state=delivery_state,
        product_collet_id=22,
        collet_rollout_id=501,
        expected_revision=7,
        target_interaction_id=target,
        response=(
            TodoProductInteractionResponse("RE_DO", "已重新执行")
            if kind is TodoProductInteractionKind.HUMAN_MESSAGE
            else TodoProductInteractionResponse("SHUTDOWN", "已停止")
        ),
        failure_code=None,
        created_at="2026-11-27T08:00:00",
        updated_at="2026-11-27T08:00:01",
    )


def test_legacy_timeline_event_does_not_add_clarification_fields():
    event = TodoProductInteractionTimelineEvent(
        event_id="timeline_todo_1",
        todo_id="todo_1",
        event_type=TodoProductInteractionTimelineEventType.TODO_STARTED,
        occurred_at="2026-11-27T08:00:00Z",
        title="待办开始",
    )

    payload = TodoProductInteractionTimelineEventSchema.from_record(event).model_dump()

    assert not any(key.startswith("clarification_") for key in payload)
    assert "confirmed_at" not in payload


def test_clarification_timeline_event_serializes_its_fields():
    event = TodoProductInteractionTimelineEvent(
        event_id="timeline_clarification_required_evt_1",
        todo_id="todo_1",
        event_type=TodoProductInteractionTimelineEventType.CLARIFICATION_REQUIRED,
        occurred_at="2026-12-09T08:00:00Z",
        title="需要确认需求",
        clarification_ref="evt_1",
        clarification_question="是否包含历史数据？",
        clarification_context="范围需要确认。",
    )

    payload = TodoProductInteractionTimelineEventSchema.from_record(event).model_dump()

    assert payload["clarification_ref"] == "evt_1"
    assert payload["clarification_question"] == "是否包含历史数据？"
    assert payload["clarification_context"] == "范围需要确认。"
    assert "clarification_result" not in payload


class _Service:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def list_interactions(self, **kwargs):
        self.calls.append({"op": "list", **kwargs})
        return TodoProductInteractionPage(
            (_interaction(),),
            can_send=False,
            blocking_interaction_id="int_1",
            timeline=TodoProductInteractionTimeline(
                events=(
                    TodoProductInteractionTimelineEvent(
                        event_id="timeline_todo_1",
                        todo_id="todo_1",
                        event_type=TodoProductInteractionTimelineEventType.TODO_STARTED,
                        occurred_at="2026-11-27T08:00:00",
                        title="待办开始",
                        trigger_interaction_id="int_1",
                    ),
                )
            ),
        )

    async def send_interaction(self, **kwargs):
        self.calls.append({"op": "send", **kwargs})
        return _interaction()

    async def cancel_interaction(self, **kwargs):
        self.calls.append({"op": "cancel", **kwargs})
        return _interaction(
            interaction_id="int_1:shutdown:v1",
            kind=TodoProductInteractionKind.STOP_REQUEST,
            target="int_1",
        )


@pytest.mark.asyncio
async def test_list_route_keeps_actor_from_principal_and_returns_lock():
    service = _Service()

    result = await list_todo_product_interactions(
        todo_id="todo_1",
        request=_request(),
        principal={"user_id": "human_1"},
        user_id="human_1",
        page=2,
        page_size=10,
        service=service,
    )

    assert service.calls == [
        {
            "op": "list",
            "todo_id": "todo_1",
            "actor_id": "human_1",
            "page": 2,
            "page_size": 10,
        }
    ]
    assert result.data.can_send is False
    assert result.data.blocking_interaction_id == "int_1"
    assert result.data.items[0].response.type == "RE_DO"
    assert result.data.timeline.events[0].event_type == "todo_started"
    assert result.data.timeline.events[0].trigger_interaction_id == "int_1"
    assert result.data.timeline.error_code is None


@pytest.mark.asyncio
async def test_send_route_does_not_accept_request_or_runtime_identity():
    service = _Service()

    result = await create_todo_product_interaction(
        todo_id="todo_1",
        body=CreateTodoProductInteractionRequest(
            client_request_id="client-request-1",
            message="请重新执行",
            reply_to_interaction_id=None,
        ),
        request=_request(),
        response=_make_response(),
        principal={"user_id": "human_1"},
        user_id="human_1",
        service=service,
    )

    assert "interaction_id" not in service.calls[-1]
    assert "rollout_id" not in service.calls[-1]
    assert service.calls[-1]["actor_name"] == "human_1"
    assert service.calls[-1]["message"] == "请重新执行"
    assert result.data.delivery_state == "succeeded"
    inspect.signature(create_todo_product_interaction)
    assert result.code == 201000


@pytest.mark.asyncio
async def test_send_route_passes_verified_user_display_name_snapshot():
    service = _Service()
    principal = VerifiedCaller(
        principals=(
            UserPrincipal(
                subject=GatewayUser(
                    id="human_1",
                    username="human.one",
                    display_name="风太",
                )
            ),
        )
    )

    await create_todo_product_interaction(
        todo_id="todo_1",
        body=CreateTodoProductInteractionRequest(
            client_request_id="client-request-1",
            message="请重新执行",
            reply_to_interaction_id=None,
        ),
        request=_request(),
        response=_make_response(),
        principal=principal,
        user_id="human_1",
        service=service,
    )

    assert service.calls[-1]["actor_name"] == "风太"


@pytest.mark.asyncio
async def test_cancel_route_addresses_one_local_stop_interaction():
    service = _Service()

    result = await cancel_todo_product_interaction(
        todo_id="todo_1",
        interaction_id="int_1",
        request=_request(),
        principal={"user_id": "human_1"},
        user_id="human_1",
        service=service,
    )

    assert service.calls == [
        {
            "op": "cancel",
            "todo_id": "todo_1",
            "actor_id": "human_1",
            "actor_name": "human_1",
            "interaction_id": "int_1",
        }
    ]
    assert result.data.interaction_id == "int_1:shutdown:v1"
    assert result.data.target_interaction_id == "int_1"
    assert result.data.response.type == "SHUTDOWN"


def _make_response():
    from fastapi import Response

    return Response()
