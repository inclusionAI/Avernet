from __future__ import annotations

from types import SimpleNamespace

import pytest

from secbaas.community.api.a2a import (
    A2aGatewayRequest,
    A2aGatewayResult,
)
from secbaas.community.core.service.a2a import A2aRunExecutor


class _GatewayService:
    def __init__(self) -> None:
        self.requests: list[A2aGatewayRequest] = []

    async def execute(self, request: A2aGatewayRequest) -> A2aGatewayResult:
        self.requests.append(request)
        return A2aGatewayResult(
            f"gateway::{request.tenant}::{request.message}",
        )


class _RunRepository:
    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}

    def get_by_run_id(self, run_id: str):
        return self.rows.get(run_id)

    def update_result(self, run_id: str, content_long: str, extra: dict):
        self.rows[run_id].result = content_long
        self.rows[run_id].result_extra = extra


class _EventStore:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def append(self, run_id: str, *, chunk_type: str, payload: dict) -> None:
        self.events.append((run_id, chunk_type, payload))


@pytest.mark.asyncio
async def test_a2a_run_executor_calls_gateway_service_and_updates_run() -> None:
    run_repo = _RunRepository()
    run_repo.rows["run-123"] = SimpleNamespace(
        run_id="run-123",
        bot_id="bot-123",
        message_long="hello",
        metadata={},
        external_task_id="client-task-123",
    )
    record = SimpleNamespace(
        bot_id="bot-123",
        run_id="run-123",
        session_id="ctx-123",
        metadata={},
    )

    event_store = _EventStore()
    gateway_service = _GatewayService()
    executor = A2aRunExecutor(
        run_repository=run_repo,
        gateway_service=gateway_service,
        event_store=event_store,
    )
    await executor.execute(record)

    assert gateway_service.requests[0].task_id == "client-task-123"
    assert run_repo.rows["run-123"].result == "gateway::bot-123::hello"
    assert run_repo.rows["run-123"].result_extra["request_type"] == "a2a_task"
    assert event_store.events[-1][0] == "run-123"
    assert event_store.events[-1][1] == "A2A_TERM"
    assert event_store.events[-1][2]["state"] == "COMPLETED"


@pytest.mark.asyncio
async def test_a2a_run_executor_returns_when_run_is_missing() -> None:
    run_repo = _RunRepository()
    event_store = _EventStore()
    executor = A2aRunExecutor(
        run_repository=run_repo,
        gateway_service=_GatewayService(),
        event_store=event_store,
    )
    record = SimpleNamespace(
        run_id="missing-run",
        bot_id="bot-123",
        session_id="ctx-123",
        metadata={},
    )

    await executor.execute(record)

    assert event_store.events == []
