from __future__ import annotations

import inspect
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agentclaw.community.adapters.http.openapi_v1.task.todos.product_interaction_schemas import (
    CreateTodoProductInteractionRequest,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.router import (
    cancel_todo_product_interaction,
    create_todo_product_interaction,
    list_todo_product_interactions,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.interaction_names import (
    is_identity_like_name,
)
from agentclaw.community.adapters.http.openapi_v1.principal import require_owner_name
from agentclaw.community.core.task.todos.product_interaction_models import (
    TodoProductInteraction,
    TodoProductInteractionDeliveryState,
    TodoProductInteractionKind,
    TodoProductInteractionPage,
    TodoProductInteractionResponse,
    TodoProductInteractionSession,
    TodoProductInteractionSessionSpeaker,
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


def test_identity_like_name_normalizes_short_work_numbers():
    assert is_identity_like_name("035983", "35983") is True
    assert is_identity_like_name("35983", "35983") is True
    assert is_identity_like_name("", "35983") is True
    assert is_identity_like_name("持续", "35983") is False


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
        actor_name="human_1",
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
        actor_name="风太",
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
        actor_name="human_1",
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


class _FakeStaff:
    def __init__(self, names: dict[str, str]) -> None:
        self._names = names
        self.lookups: list[str] = []

    def get_profile_by_work_no(self, *, work_no: str):
        self.lookups.append(work_no)
        return SimpleNamespace(work_no=work_no, nick_name=self._names.get(work_no))


class _FakeInjector:
    def __init__(self, staff: _FakeStaff) -> None:
        self._staff = staff

    def get(self, key):
        return self._staff


def _request_with_staff(staff: _FakeStaff):
    request = _request()
    request.scope["app"] = SimpleNamespace(
        state=SimpleNamespace(injector=_FakeInjector(staff))
    )
    return request


class _HistoricalNameService(_Service):
    async def list_interactions(self, **kwargs):
        self.calls.append({"op": "list", **kwargs})
        return TodoProductInteractionPage(
            (
                replace(
                    _interaction(),
                    actor_id="149844",
                    actor_name=None,
                ),
            ),
            can_send=True,
            blocking_interaction_id=None,
            timeline=TodoProductInteractionTimeline(
                sessions=(
                    TodoProductInteractionSession(
                        session_id="human-session",
                        speaker=TodoProductInteractionSessionSpeaker.HUMAN,
                        started_at="2026-11-27T08:00:00",
                        actor_id="149844",
                        actor_name=None,
                        interaction_ids=("int_1",),
                    ),
                )
            ),
        )


@pytest.mark.asyncio
async def test_owner_name_dependency_resolves_staff_nickname_for_work_number():
    staff = _FakeStaff({"149844": "持续"})
    principal = VerifiedCaller(
        principals=(
            UserPrincipal(subject=GatewayUser(id="149844", username="149844")),
        )
    )

    name = await require_owner_name(
        request=_request_with_staff(staff),
        user_id="149844",
        principal=principal,
    )

    assert name == "持续"
    assert staff.lookups == ["149844"]


@pytest.mark.asyncio
async def test_list_route_backfills_historical_actor_name_from_directory():
    staff = _FakeStaff({"149844": "持续"})
    service = _HistoricalNameService()

    result = await list_todo_product_interactions(
        todo_id="todo_1",
        request=_request_with_staff(staff),
        principal={"user_id": "human_1"},
        user_id="human_1",
        page=1,
        page_size=20,
        service=service,
    )

    assert result.data.items[0].actor_name == "持续"
    assert result.data.timeline.sessions[0].actor_name == "持续"


class _WorkNumberNameService(_Service):
    async def list_interactions(self, **kwargs):
        self.calls.append({"op": "list", **kwargs})
        return TodoProductInteractionPage(
            (replace(_interaction(), actor_id="149844", actor_name="149844"),),
            can_send=True,
            blocking_interaction_id=None,
            timeline=TodoProductInteractionTimeline(
                sessions=(
                    TodoProductInteractionSession(
                        session_id="human-session",
                        speaker=TodoProductInteractionSessionSpeaker.HUMAN,
                        started_at="2026-11-27T08:00:00",
                        actor_id="149844",
                        actor_name="149844",
                        interaction_ids=("int_1",),
                    ),
                )
            ),
        )


@pytest.mark.asyncio
async def test_list_route_replaces_work_number_actor_name_with_nickname():
    staff = _FakeStaff({"149844": "持续"})
    service = _WorkNumberNameService()

    result = await list_todo_product_interactions(
        todo_id="todo_1",
        request=_request_with_staff(staff),
        principal={"user_id": "human_1"},
        user_id="human_1",
        page=1,
        page_size=20,
        service=service,
    )

    assert result.data.items[0].actor_name == "持续"
    assert result.data.timeline.sessions[0].actor_name == "持续"
    assert staff.lookups == ["149844"]


class _SnapshotNameService(_Service):
    async def list_interactions(self, **kwargs):
        self.calls.append({"op": "list", **kwargs})
        return TodoProductInteractionPage(
            (replace(_interaction(), actor_id="149844", actor_name="旧花名"),),
            can_send=True,
            blocking_interaction_id=None,
            timeline=TodoProductInteractionTimeline(
                sessions=(
                    TodoProductInteractionSession(
                        session_id="human-session",
                        speaker=TodoProductInteractionSessionSpeaker.HUMAN,
                        started_at="2026-11-27T08:00:00",
                        actor_id="149844",
                        actor_name="旧花名",
                        interaction_ids=("int_1",),
                    ),
                )
            ),
        )


@pytest.mark.asyncio
async def test_list_route_preserves_existing_display_name_snapshot():
    staff = _FakeStaff({"149844": "持续"})
    service = _SnapshotNameService()

    result = await list_todo_product_interactions(
        todo_id="todo_1",
        request=_request_with_staff(staff),
        principal={"user_id": "human_1"},
        user_id="human_1",
        page=1,
        page_size=20,
        service=service,
    )

    assert result.data.items[0].actor_name == "旧花名"
    assert result.data.timeline.sessions[0].actor_name == "旧花名"
    assert staff.lookups == []


@pytest.mark.asyncio
async def test_owner_name_dependency_does_not_use_gateway_username_as_display_name():
    principal = VerifiedCaller(
        principals=(
            UserPrincipal(
                subject=GatewayUser(id="149844", username="auth@example.test")
            ),
        )
    )

    name = await require_owner_name(
        request=_request(),
        user_id="149844",
        principal=principal,
    )

    assert name == "149844"


class _FailingInjector:
    def get(self, key):
        raise RuntimeError("not wired")


class _FailingStaff:
    def get_profile_by_work_no(self, *, work_no: str):
        raise RuntimeError("directory down")


@pytest.mark.asyncio
async def test_owner_name_dependency_degrades_when_reader_resolution_fails():
    request = _request()
    request.scope["app"] = SimpleNamespace(
        state=SimpleNamespace(injector=_FailingInjector())
    )
    principal = VerifiedCaller(
        principals=(
            UserPrincipal(subject=GatewayUser(id="149844", username="149844")),
        )
    )

    name = await require_owner_name(
        request=request,
        user_id="149844",
        principal=principal,
    )

    assert name == "149844"


@pytest.mark.asyncio
async def test_owner_name_dependency_degrades_when_directory_lookup_fails():
    principal = VerifiedCaller(
        principals=(
            UserPrincipal(subject=GatewayUser(id="149844", username="149844")),
        )
    )

    name = await require_owner_name(
        request=_request_with_staff(_FailingStaff()),
        user_id="149844",
        principal=principal,
    )

    assert name == "149844"
