"""Todo cancellation must stop a bound Product runtime before local persistence."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.feedback_shutdown import (
    EXPLICIT_STOP_COMMAND,
    is_explicit_shutdown_request,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.views import (
    CollaborationRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
    RolloutList,
)
from agentclaw.community.core.task.todos.errors import (
    TodoProductRuntimeStopError,
    TodoStateConflictError,
)
from agentclaw.community.core.task.todos.models import TodoMode, TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_stage_service import (
    TodoStageService,
)
from agentclaw.community.adapters.http.openapi_v1.task.errors_todo import (
    TODO_HTTP_ERRORS,
)

NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


def _todo(**overrides: Any) -> TodoRecord:
    values: dict[str, Any] = {
        "todo_id": "todo_1",
        "space_id": 7,
        "title": "Implement feature",
        "description": "",
        "bot_id": "bot_1",
        "bot_name": "Coding Bot",
        "status": TodoStatus.IN_PROGRESS,
        "collab_context_id": None,
        "created_by": "owner_1",
        "owner_id": "owner_1",
        "created_at": NOW,
        "updated_at": NOW,
        "product_collet_id": 22,
    }
    values.update(overrides)
    return TodoRecord(**values)


def _legacy_rollouts(*, stopped: bool = False) -> RolloutList:
    rollout = ColletRollout(
        collet_id=22,
        rollout_id=101,
        stages=[],
        content="Implement feature",
        status=StatusEnum.RUNNING,
    )
    return RolloutList([rollout], 3, 101, stopped)


def _dsl_rollouts() -> RolloutList:
    head = CollaborationRollout(
        '{"id":101,"root_rollout_id":101,"predecessor_id":null,'
        '"generation":1,"status":"RUNNING","stages":[]}'
    )
    return RolloutList([head], 4, None, False)


class _Repository:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo
        self.cancel_calls: list[dict[str, Any]] = []

    def get_todo(self, **_: Any) -> TodoRecord:
        return self.todo

    def list_stages(self, **_: Any) -> tuple:
        return ()

    def cancel_todo(self, *, todo_id: str, reason: str | None = None) -> TodoRecord:
        self.cancel_calls.append({"todo_id": todo_id, "reason": reason})
        self.todo = replace(self.todo, status=TodoStatus.CANCELLED)
        return self.todo


class _Spaces:
    def require_space_member(self, **_: Any) -> None:
        return None

    def get_space_role(self, **_: Any) -> str:
        return "member"


class _Products:
    def __init__(
        self,
        *,
        rollouts: RolloutList,
        result: InteractiveResult | Exception | None = None,
        query_exception: Exception | None = None,
    ) -> None:
        self.rollouts = rollouts
        self.result = result or InteractiveResult(
            type=AdjustTypeEnum.SHUTDOWN, message="已停止"
        )
        self.query_exception = query_exception
        self.calls: list[dict[str, Any]] = []

    async def query_collet_rollout(self, collet_id: int, all_rollout: bool = True):
        self.calls.append(
            {"op": "query", "collet_id": collet_id, "all_rollout": all_rollout}
        )
        if self.query_exception is not None:
            raise self.query_exception
        return self.rollouts

    async def interactive(
        self, collet_rollout_id: int, interactive_uuid: str, interactive_context: str
    ) -> InteractiveResult:
        self.calls.append(
            {
                "op": "interactive",
                "rollout_id": collet_rollout_id,
                "request_id": interactive_uuid,
                "content": interactive_context,
            }
        )
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Progress:
    async def report_internal(self, *_: Any, **__: Any) -> dict:
        return {}


def _service(
    todo: TodoRecord, products: _Products
) -> tuple[TodoStageService, _Repository]:
    repository = _Repository(todo)
    service = TodoStageService(
        repository=repository,
        space_access=_Spaces(),
        product_profiles=products,
        rollout_progress=_Progress(),
    )
    return service, repository


def test_legacy_bound_cancel_stops_runtime_then_persists() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts())
        service, repository = _service(_todo(), products)

        result = await service.cancel(
            todo_id="todo_1", actor_id="owner_1", reason="No longer needed"
        )

        assert result.status is TodoStatus.CANCELLED
        assert products.calls == [
            {"op": "query", "collet_id": 22, "all_rollout": False},
            {
                "op": "interactive",
                "rollout_id": 101,
                "request_id": "todo_cancel:todo_1:v1",
                "content": EXPLICIT_STOP_COMMAND,
            },
        ]
        assert repository.cancel_calls == [
            {"todo_id": "todo_1", "reason": "No longer needed"}
        ]

    asyncio.run(scenario())


def test_legacy_stop_command_is_accepted_by_the_real_shutdown_gate() -> None:
    assert is_explicit_shutdown_request(EXPLICIT_STOP_COMMAND) is True


def test_bound_cancel_keeps_local_state_when_runtime_rejects_stop() -> None:
    async def scenario() -> None:
        products = _Products(
            rollouts=_legacy_rollouts(),
            result=InteractiveResult(type=AdjustTypeEnum.RE_DO, message="继续执行"),
        )
        service, repository = _service(_todo(), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoStateConflictError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoStateConflictError")

        assert repository.cancel_calls == []
        assert repository.todo.status is TodoStatus.IN_PROGRESS

    asyncio.run(scenario())


def test_dsl_bound_cancel_sends_typed_stop_command() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_dsl_rollouts())
        service, repository = _service(_todo(mode=TodoMode.PLATFORM_AUTO), products)

        result = await service.cancel(todo_id="todo_1", actor_id="owner_1")

        assert result.status is TodoStatus.CANCELLED
        interactive = products.calls[-1]
        assert interactive["op"] == "interactive"
        assert interactive["rollout_id"] == 101
        assert interactive["request_id"] == "todo_cancel:todo_1:v1"
        assert interactive["content"] == '{"kind":"stop"}'
        assert repository.cancel_calls

    asyncio.run(scenario())


def test_cancel_already_stopped_runtime_skips_protocol_interaction() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts(stopped=True))
        service, repository = _service(_todo(), products)

        await service.cancel(todo_id="todo_1", actor_id="owner_1")

        assert [call["op"] for call in products.calls] == ["query"]
        assert repository.cancel_calls

    asyncio.run(scenario())


def test_cancel_unbound_todo_never_calls_protocol_layer() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts())
        service, repository = _service(
            _todo(product_collet_id=None, collab_context_id=None), products
        )

        await service.cancel(todo_id="todo_1", actor_id="owner_1")

        assert products.calls == []
        assert repository.cancel_calls

    asyncio.run(scenario())


def test_completed_todo_cannot_be_cancelled() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts())
        service, repository = _service(_todo(status=TodoStatus.COMPLETED), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoStateConflictError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoStateConflictError")

        assert products.calls == []
        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_repeated_cancel_returns_terminal_state_without_runtime_call() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts())
        service, repository = _service(_todo(status=TodoStatus.CANCELLED), products)

        result = await service.cancel(todo_id="todo_1", actor_id="owner_1")

        assert result.status is TodoStatus.CANCELLED
        assert products.calls == []
        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_runtime_stop_transport_failure_maps_to_runtime_stop_error() -> None:
    async def scenario() -> None:
        products = _Products(
            rollouts=_legacy_rollouts(), result=RuntimeError("runtime down")
        )
        service, repository = _service(_todo(), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoProductRuntimeStopError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoProductRuntimeStopError")

        assert repository.cancel_calls == []
        assert repository.todo.status is TodoStatus.IN_PROGRESS

    asyncio.run(scenario())


def test_dsl_non_shutdown_result_keeps_local_state() -> None:
    async def scenario() -> None:
        products = _Products(
            rollouts=_dsl_rollouts(),
            result=InteractiveResult(type=AdjustTypeEnum.DO_NOTHING, message="保持"),
        )
        service, repository = _service(_todo(mode=TodoMode.PLATFORM_AUTO), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoStateConflictError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoStateConflictError")

        assert repository.cancel_calls == []
        assert repository.todo.status is TodoStatus.IN_PROGRESS

    asyncio.run(scenario())


def test_malformed_dsl_snapshot_maps_to_runtime_stop_error() -> None:
    async def scenario() -> None:
        products = _Products(rollouts=RolloutList([object()], 1, None, False))
        service, repository = _service(_todo(mode=TodoMode.PLATFORM_AUTO), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoProductRuntimeStopError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoProductRuntimeStopError")

        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_runtime_query_failure_maps_to_runtime_stop_error() -> None:
    async def scenario() -> None:
        products = _Products(
            rollouts=_legacy_rollouts(), query_exception=RuntimeError("db down")
        )
        service, repository = _service(_todo(), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoProductRuntimeStopError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoProductRuntimeStopError")

        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_protocol_domain_conflict_is_preserved() -> None:
    async def scenario() -> None:
        from agentclaw.community.core.task.context_collab.errors import (
            ContextCollabVersionConflict,
        )

        products = _Products(
            rollouts=_legacy_rollouts(),
            result=ContextCollabVersionConflict("stale rollout"),
        )
        service, repository = _service(_todo(), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except ContextCollabVersionConflict:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected ContextCollabVersionConflict")

        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_stop_timeout_maps_to_runtime_stop_error() -> None:
    async def scenario() -> None:
        products = _Products(
            rollouts=_legacy_rollouts(), result=TimeoutError("slow runtime")
        )
        service, repository = _service(_todo(), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoProductRuntimeStopError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoProductRuntimeStopError")

        assert repository.cancel_calls == []

    asyncio.run(scenario())


def test_concurrent_cancel_returns_terminal_state() -> None:
    class _ConcurrentRepository(_Repository):
        def cancel_todo(self, *, todo_id: str, reason: str | None = None):
            self.todo = replace(self.todo, status=TodoStatus.CANCELLED)
            raise TodoStateConflictError("already cancelled")

    async def scenario() -> None:
        products = _Products(rollouts=_legacy_rollouts())
        repository = _ConcurrentRepository(_todo())
        service = TodoStageService(
            repository=repository,
            space_access=_Spaces(),
            product_profiles=products,
            rollout_progress=_Progress(),
        )

        result = await service.cancel(todo_id="todo_1", actor_id="owner_1")

        assert result.status is TodoStatus.CANCELLED

    asyncio.run(scenario())


def test_runtime_stop_error_maps_to_502() -> None:
    status, _ = TODO_HTTP_ERRORS[TodoProductRuntimeStopError]
    assert status == 502


def test_pending_dsl_collet_without_rollout_fails_closed() -> None:
    async def scenario() -> None:
        # PlatformAutoService has not resolved the mode yet: query returns no
        # rollout. Cancellation must not claim a shutdown or mutate local state.
        products = _Products(rollouts=RolloutList([], 1, None, False))
        service, repository = _service(_todo(mode=TodoMode.PLATFORM_AUTO), products)

        try:
            await service.cancel(todo_id="todo_1", actor_id="owner_1")
        except TodoStateConflictError:
            pass
        else:  # pragma: no cover - explicit failure shape
            raise AssertionError("expected TodoStateConflictError")

        assert [call["op"] for call in products.calls] == ["query"]
        assert repository.cancel_calls == []
        assert repository.todo.status is TodoStatus.IN_PROGRESS

    asyncio.run(scenario())
