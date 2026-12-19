from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest

from secbaas.community.api.a2a import A2aGatewayChunk, A2aGatewayRequest
from secbaas.community.core.service.a2a import A2aRunExecutor


class _GatewayService:
    def __init__(self) -> None:
        self.requests: list[A2aGatewayRequest] = []
        self.chunks: tuple[A2aGatewayChunk, ...] = ()
        self.failure: Exception | None = None

    async def stream(
        self, request: A2aGatewayRequest
    ) -> AsyncIterator[A2aGatewayChunk]:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        for chunk in self.chunks:
            yield chunk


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


def _executor(
    gateway_service: _GatewayService,
) -> tuple[A2aRunExecutor, _RunRepository, _EventStore, SimpleNamespace]:
    run_repo = _RunRepository()
    run_repo.rows["run-123"] = SimpleNamespace(
        run_id="run-123",
        bot_id="bot-123",
        message_long="hello",
        metadata={},
    )
    record = SimpleNamespace(
        bot_id="bot-123",
        run_id="run-123",
        session_id="ctx-123",
        metadata={},
    )
    event_store = _EventStore()
    return (
        A2aRunExecutor(
            run_repository=run_repo,
            gateway_service=gateway_service,
            event_store=event_store,
        ),
        run_repo,
        event_store,
        record,
    )


@pytest.mark.asyncio
async def test_a2a_run_executor_streams_chunks_into_delta_events() -> None:
    gateway_service = _GatewayService()
    gateway_service.chunks = (
        A2aGatewayChunk("gateway::"),
        A2aGatewayChunk("bot-123::hello"),
    )
    executor, run_repo, event_store, record = _executor(gateway_service)

    await executor.execute(record)

    assert gateway_service.requests[0].task_id == record.run_id
    assert run_repo.rows["run-123"].result == "gateway::bot-123::hello"
    assert run_repo.rows["run-123"].result_extra["request_type"] == "a2a_task"
    assert [chunk_type for _run, chunk_type, _payload in event_store.events] == [
        "A2A_STATUS",
        "A2A_DELTA",
        "A2A_DELTA",
        "A2A_TERM",
    ]
    assert [
        payload["text"]
        for _run, kind, payload in event_store.events
        if kind == "A2A_DELTA"
    ] == [
        "gateway::",
        "bot-123::hello",
    ]
    assert event_store.events[-1][1] == "A2A_TERM"
    assert event_store.events[-1][2]["state"] == "COMPLETED"
    assert event_store.events[-1][2]["text"] == "gateway::bot-123::hello"


@pytest.mark.asyncio
async def test_a2a_run_executor_merges_chunk_metadata_into_terminal_projection() -> (
    None
):
    gateway_service = _GatewayService()
    gateway_service.chunks = (A2aGatewayChunk("", {"provider": "stub"}),)
    executor, run_repo, event_store, record = _executor(gateway_service)

    await executor.execute(record)

    assert run_repo.rows["run-123"].result_extra["provider"] == "stub"
    assert event_store.events[-1][2]["provider"] == "stub"


@pytest.mark.asyncio
async def test_a2a_run_executor_terminates_failed_stream_without_leaking_error() -> (
    None
):
    gateway_service = _GatewayService()
    gateway_service.chunks = (A2aGatewayChunk("partial"),)
    gateway_service.failure = RuntimeError("private downstream diagnostic")
    executor, run_repo, event_store, record = _executor(gateway_service)

    with pytest.raises(RuntimeError):
        await executor.execute(record)

    assert "result" not in vars(run_repo.rows["run-123"])
    assert event_store.events[-1][1] == "A2A_TERM"
    assert event_store.events[-1][2]["state"] == "FAILED"
    assert "private downstream diagnostic" not in str(event_store.events[-1][2])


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
