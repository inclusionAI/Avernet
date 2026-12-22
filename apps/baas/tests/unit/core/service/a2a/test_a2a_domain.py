from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest

from secbaas.community.api.a2a import A2aGatewayRequest
from secbaas.community.core.service.a2a._dispatch import A2aRunDispatcher
from secbaas.community.core.service.a2a._event_store import A2aEvent, A2aEventStore
from secbaas.community.core.service.a2a._request_executor_router import (
    RequestExecutorRouter,
)
from secbaas.community.core.service.a2a._task_engine import A2aTaskEngine


@dataclass
class FakeChunk:
    run_id: str
    seq: int
    chunk_type: str
    content: str
    metadata: str | None = None


class FakeChunkRepository:
    def __init__(self) -> None:
        self.chunks: list[FakeChunk] = []

    def insert_chunk(
        self,
        *,
        run_id: str,
        seq: int,
        chunk_type: str,
        content: str | None = None,
        metadata: str | None = None,
    ) -> bool:
        self.chunks.append(FakeChunk(run_id, seq, chunk_type, content or "", metadata))
        return True

    def get_chunks_after(self, run_id: str, last_seq: int, *, limit: int = 50):
        return [c for c in self.chunks if c.run_id == run_id and c.seq > last_seq][
            :limit
        ]

    def get_max_seq(self, run_id: str) -> int | None:
        seqs = [c.seq for c in self.chunks if c.run_id == run_id]
        return max(seqs) if seqs else None


class FakeRunRepository:
    def __init__(self) -> None:
        self.runs: dict[str, dict[str, object]] = {}

    def insert_run(
        self,
        *,
        run_id: str,
        bot_id: str,
        api_key_prefix: str,
        message_long: str,
        metadata: dict,
    ) -> str:
        self.runs[run_id] = {
            "run_id": run_id,
            "bot_id": bot_id,
            "api_key_prefix": api_key_prefix,
            "message_long": message_long,
            "metadata": metadata,
            "status": "PENDING",
        }
        return run_id

    def get_by_run_id(self, run_id: str):
        return self.runs.get(run_id)

    def update_aborted(self, run_id: str, reason: str) -> None:
        self.runs[run_id]["status"] = "ABORTED"
        self.runs[run_id]["error"] = reason


class FakeQueueRepository:
    def __init__(self) -> None:
        self.queued: list[dict[str, object]] = []
        self.aborted: list[str] = []

    def insert_queue(
        self,
        *,
        run_id: str,
        bot_id: str,
        session_id: str | None = None,
        meta: dict | None = None,
    ) -> str:
        self.queued.append(
            {
                "run_id": run_id,
                "bot_id": bot_id,
                "session_id": session_id,
                "meta": meta or {},
            }
        )
        return run_id

    def request_abort(self, run_id: str) -> bool:
        self.aborted.append(run_id)
        return True


@pytest.mark.asyncio
@pytest.mark.parametrize("task_id", ["server-task-123", ""])
async def test_a2a_run_dispatcher_uses_one_id_for_task_and_run(task_id: str) -> None:
    run_repo = FakeRunRepository()
    queue_repo = FakeQueueRepository()
    chunk_repo = FakeChunkRepository()
    event_store = A2aEventStore(chunk_repo)
    dispatcher = A2aRunDispatcher(run_repo, queue_repo, event_store)

    receipt = await dispatcher.dispatch(
        A2aGatewayRequest(
            tenant="bot-123",
            task_id=task_id,
            context_id="session-123",
            message="hello",
            metadata={"task_id": "not-the-id", "external_task_id": "not-the-id"},
        )
    )

    assert receipt.task_id == receipt.run_id
    if task_id:
        assert receipt.run_id == task_id
    else:
        assert UUID(receipt.run_id).version == 4
    assert run_repo.runs[receipt.run_id]["status"] == "PENDING"
    assert run_repo.runs[receipt.run_id]["metadata"]["request_type"] == "a2a_task"
    assert run_repo.runs[receipt.run_id]["metadata"]["task_id"] == receipt.run_id
    assert "external_task_id" not in run_repo.runs[receipt.run_id]["metadata"]
    assert queue_repo.queued[0]["run_id"] == receipt.run_id
    assert queue_repo.queued[0]["meta"]["task_id"] == receipt.task_id
    assert queue_repo.queued[0]["bot_id"] == "bot-123"
    assert chunk_repo.chunks[0].run_id == receipt.run_id
    assert json.loads(chunk_repo.chunks[0].content)["task_id"] == receipt.task_id
    assert chunk_repo.chunks[0].chunk_type == "A2A_TASK"


@pytest.mark.asyncio
async def test_a2a_run_dispatcher_stamps_traceparent_into_queue_meta() -> None:
    run_repo = FakeRunRepository()
    queue_repo = FakeQueueRepository()
    chunk_repo = FakeChunkRepository()
    event_store = A2aEventStore(chunk_repo)
    dispatcher = A2aRunDispatcher(run_repo, queue_repo, event_store)
    carrier = {"traceparent": "00-abc-def-03"}
    mock_tracer = MagicMock()
    mock_tracer.inject_context = MagicMock(side_effect=lambda c: c.update(carrier))

    with patch(
        "secbaas.community.core.service.a2a._dispatch.get_tracer_plugin",
        return_value=mock_tracer,
    ):
        receipt = await dispatcher.dispatch(
            A2aGatewayRequest(
                tenant="bot-123",
                task_id="run-trace",
                context_id="session-123",
                message="hello",
                metadata={},
            )
        )

    queue_meta = queue_repo.queued[0]["meta"]
    assert queue_meta["traceparent"] == carrier
    assert queue_meta["task_id"] == receipt.task_id
    assert "traceparent" not in run_repo.runs[receipt.run_id]["metadata"]
    event_payload = json.loads(chunk_repo.chunks[0].content)
    assert "traceparent" not in event_payload


@pytest.mark.asyncio
async def test_a2a_run_dispatcher_omits_traceparent_without_active_span() -> None:
    run_repo = FakeRunRepository()
    queue_repo = FakeQueueRepository()
    dispatcher = A2aRunDispatcher(
        run_repo, queue_repo, A2aEventStore(FakeChunkRepository())
    )

    await dispatcher.dispatch(
        A2aGatewayRequest(
            tenant="bot-123",
            task_id="run-no-trace",
            context_id="session-123",
            message="hello",
            metadata={},
        )
    )

    assert "traceparent" not in queue_repo.queued[0]["meta"]


def test_a2a_task_engine_looks_up_the_run_by_task_id() -> None:
    run = SimpleNamespace(
        run_id="baas-run-123",
        bot_id="bot-123",
        status="PENDING",
        completed_at=None,
    )

    class RunRepository:
        def get_by_run_id(self, run_id: str):
            return run if run_id == run.run_id else None

    engine = A2aTaskEngine(
        RunRepository(),
        FakeQueueRepository(),
        A2aEventStore(FakeChunkRepository()),
    )

    projected = engine.get(run.run_id)

    assert projected["task_id"] == run.run_id
    assert projected["run_id"] == "baas-run-123"
    assert projected["status"] == "PENDING"


def test_a2a_event_store_retries_after_concurrent_sequence_claim() -> None:
    class RacingChunkRepository(FakeChunkRepository):
        def __init__(self) -> None:
            super().__init__()
            self.injected_conflict = False

        def insert_chunk(self, **kwargs) -> bool:
            if kwargs["seq"] == 1 and not self.injected_conflict:
                self.injected_conflict = True
                self.chunks.append(
                    FakeChunk(
                        kwargs["run_id"],
                        1,
                        "OTHER_WRITER",
                        kwargs.get("content") or "",
                        kwargs.get("metadata"),
                    )
                )
                return False
            return super().insert_chunk(**kwargs)

    repo = RacingChunkRepository()
    store = A2aEventStore(repo)

    store.append("run-123", chunk_type="A2A_STATUS", payload={"state": "WORKING"})

    assert [chunk.seq for chunk in repo.chunks] == [1, 2]
    assert repo.chunks[0].chunk_type == "OTHER_WRITER"
    assert repo.chunks[1].chunk_type == "A2A_STATUS"


def test_a2a_event_store_fails_after_exhausted_sequence_retries() -> None:
    class AlwaysConflictedRepository(FakeChunkRepository):
        def insert_chunk(self, **kwargs) -> bool:
            return False

    store = A2aEventStore(AlwaysConflictedRepository())

    with pytest.raises(RuntimeError, match="could not allocate next A2A event"):
        store.append("run-123", chunk_type="A2A_STATUS", payload={})


def test_a2a_event_store_appends_and_reads_protocol_frames() -> None:
    repo = FakeChunkRepository()
    store = A2aEventStore(repo)

    store.append(
        "run-123",
        chunk_type="A2A_STATUS",
        payload={"state": "WORKING"},
    )
    store.append(
        "run-123",
        chunk_type="A2A_TERM",
        payload={"state": "COMPLETED"},
    )

    events = store.read("run-123", last_seq=1)

    assert len(events) == 1
    assert events[0].seq == 2
    assert events[0].chunk_type == "A2A_TERM"
    assert events[0].payload["state"] == "COMPLETED"


class RecordingCache:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        self.values[key] = value

    def close(self) -> None:
        pass


def test_a2a_event_store_publishes_watermark_after_each_append() -> None:
    cache = RecordingCache()
    store = A2aEventStore(FakeChunkRepository(), cache)

    store.append("run-123", chunk_type="A2A_STATUS", payload={"state": "WORKING"})
    store.append("run-123", chunk_type="A2A_DELTA", payload={"text": "hi"})
    engine = A2aTaskEngine(FakeRunRepository(), FakeQueueRepository(), store)

    assert cache.values == {"run:run-123:seq": "2:A2A_DELTA"}
    assert store.watermark("run-123") == "2:A2A_DELTA"
    assert engine.get_watermark("run-123") == "2:A2A_DELTA"


def test_a2a_event_store_watermark_is_best_effort() -> None:
    class BrokenCache:
        def get(self, key: str) -> str | None:
            raise RuntimeError("kv down")

        def set(self, key: str, value: str, ttl_seconds: int) -> None:
            raise RuntimeError("kv down")

    without_cache = A2aEventStore(FakeChunkRepository())
    assert without_cache.watermark("run-123") is None

    store = A2aEventStore(FakeChunkRepository(), BrokenCache())
    store.append("run-123", chunk_type="A2A_TERM", payload={"state": "COMPLETED"})

    assert store.watermark("run-123") is None
    assert [event.chunk_type for event in store.read("run-123")] == ["A2A_TERM"]


def test_a2a_event_store_decodes_empty_non_dict_and_invalid_content() -> None:
    class FakeChunk:
        def __init__(self, content: str | None) -> None:
            self.run_id = "run-123"
            self.seq = 1
            self.chunk_type = "A2A_TASK"
            self.content = content
            self.metadata = None

    class FakeContentRepository:
        def get_chunks_after(
            self,
            run_id: str,
            last_seq: int,
            *,
            limit: int = 50,
        ) -> list[FakeChunk]:
            return [
                FakeChunk(None),
                FakeChunk("[1,2,3]"),
                FakeChunk("{invalid-json"),
            ]

    store = A2aEventStore(FakeContentRepository())

    events = store.read("run-123")

    assert [event.payload for event in events] == [{}, {}, {}]


def test_a2a_task_engine_get_and_events_use_persisted_records() -> None:
    run = SimpleNamespace(
        run_id="run-123",
        bot_id="bot-123",
        status="COMPLETED",
        completed_at="2026-12-15T00:00:00Z",
    )

    class FakeTaskRunRepository:
        def get_by_run_id(self, run_id: str):
            return run if run_id == run.run_id else None

    event = A2aEvent(
        run_id="run-123",
        seq=1,
        chunk_type="A2A_TASK",
        payload={"state": "SUBMITTED"},
    )

    class FakeEventStore:
        def read(
            self,
            run_id: str,
            *,
            last_seq: int = 0,
            limit: int = 100,
        ) -> list[A2aEvent]:
            assert run_id == "run-123"
            assert last_seq == 2
            assert limit == 10
            return [event]

    engine = A2aTaskEngine(
        FakeTaskRunRepository(),
        FakeQueueRepository(),
        FakeEventStore(),
    )

    assert engine.get("run-123") == {
        "task_id": "run-123",
        "run_id": "run-123",
        "bot_id": "bot-123",
        "status": "COMPLETED",
        "completed_at": "2026-12-15T00:00:00Z",
    }
    assert engine.get_events("run-123", last_seq=2, limit=10) == [event]


@pytest.mark.asyncio
async def test_a2a_task_engine_wait_result_is_bounded() -> None:
    run = SimpleNamespace(
        run_id="run-123",
        bot_id="bot-123",
        status="PENDING",
        result_content=None,
        result_content_long=None,
        error=None,
    )

    class TimeoutRunRepository:
        def get_by_run_id(self, run_id: str):
            return run if run_id == run.run_id else None

        def update_timeout(self, run_id: str, error: str) -> None:
            run.status = "TIME_OUT"
            run.error = error

    chunk_repo = FakeChunkRepository()
    engine = A2aTaskEngine(
        TimeoutRunRepository(),
        FakeQueueRepository(),
        A2aEventStore(chunk_repo),
    )

    result = await engine.wait_result(
        "run-123",
        timeout_seconds=0.01,
        poll_interval=0.001,
    )

    assert result.task_id == "run-123"
    assert result.status == "TIME_OUT"
    assert "timed out" in result.error
    assert chunk_repo.chunks[-1].chunk_type == "A2A_TERM"
    assert json.loads(chunk_repo.chunks[-1].content)["state"] == "TIME_OUT"


@pytest.mark.asyncio
async def test_a2a_task_engine_rejects_nonpositive_wait_limits() -> None:
    engine = A2aTaskEngine(
        FakeRunRepository(),
        FakeQueueRepository(),
        A2aEventStore(FakeChunkRepository()),
    )

    with pytest.raises(ValueError, match="timeout_seconds"):
        await engine.wait_result("run-123", timeout_seconds=0)
    with pytest.raises(ValueError, match="poll_interval"):
        await engine.wait_result("run-123", poll_interval=0)


@pytest.mark.asyncio
async def test_a2a_task_engine_waits_for_terminal_result() -> None:
    run = SimpleNamespace(
        run_id="run-123",
        bot_id="bot-123",
        status="COMPLETED",
        result_content="hello",
        result_content_long=None,
        error=None,
    )

    class RunRepository:
        def get_by_run_id(self, run_id: str):
            return run if run_id == run.run_id else None

    engine = A2aTaskEngine(
        RunRepository(),
        FakeQueueRepository(),
        A2aEventStore(FakeChunkRepository()),
    )

    result = await engine.wait_result("run-123")

    assert result.task_id == "run-123"
    assert result.status == "COMPLETED"
    assert result.text == "hello"
    assert result.error is None


def test_a2a_task_engine_rejects_missing_task() -> None:
    class FakeTaskRunRepository:
        def get_by_run_id(self, run_id: str):
            return None

    engine = A2aTaskEngine(
        FakeTaskRunRepository(),
        FakeQueueRepository(),
        A2aEventStore(FakeChunkRepository()),
    )

    with pytest.raises(KeyError):
        engine.get("missing-run")


def test_a2a_task_engine_cancel_rejects_missing_and_terminal_tasks() -> None:
    def _engine(status: str) -> A2aTaskEngine:
        run = SimpleNamespace(run_id="run-123", bot_id="bot-123", status=status)

        class RunRepository:
            def get_by_run_id(self, run_id: str):
                return run if run_id == run.run_id else None

        return A2aTaskEngine(
            RunRepository(),  # type: ignore[arg-type]
            FakeQueueRepository(),
            A2aEventStore(FakeChunkRepository()),
        )

    assert _engine("RUNNING").cancel("missing-run") is False
    assert _engine("COMPLETED").cancel("run-123") is False


@pytest.mark.asyncio
async def test_request_executor_router_selects_a2a_executor() -> None:
    class Router:
        def __init__(self, name: str) -> None:
            self.name = name
            self.executed = False

        async def execute(self, record) -> None:
            self.executed = True

    message_executor = Router("message")
    a2a_executor = Router("a2a")
    router = RequestExecutorRouter(message_executor, a2a_executor)

    record = type(
        "Record",
        (),
        {
            "run_id": "run-123",
            "bot_id": "bot-123",
            "meta": {"request_type": "a2a_task"},
        },
    )()
    await router.execute(record)

    assert a2a_executor.executed is True
    assert message_executor.executed is False


@pytest.mark.asyncio
async def test_a2a_task_engine_cancels_persisted_run() -> None:
    run = SimpleNamespace(run_id="run-123", bot_id="bot-123", status="RUNNING")

    class FakeTaskRunRepository:
        def get_by_run_id(self, run_id: str):
            return run if run_id == run.run_id else None

        def update_aborted(self, run_id: str, reason: str) -> None:
            run.status = "ABORTED"

    run_repo = FakeTaskRunRepository()
    queue_repo = FakeQueueRepository()
    chunk_repo = FakeChunkRepository()
    event_store = A2aEventStore(chunk_repo)
    engine = A2aTaskEngine(run_repo, queue_repo, event_store)

    assert engine.cancel("run-123") is True
    assert run.status == "ABORTED"
    assert queue_repo.aborted == ["run-123"]
    assert chunk_repo.chunks[-1].chunk_type == "A2A_TERM"
    assert json.loads(chunk_repo.chunks[-1].content)["state"] == "CANCELED"


@pytest.mark.asyncio
async def test_request_executor_router_routes_normal_run_to_message_executor() -> None:
    class Executor:
        def __init__(self, name: str) -> None:
            self.name = name
            self.executed = False

        async def execute(self, record) -> None:
            self.executed = True

    message = Executor("message")
    a2a = Executor("a2a")
    router = RequestExecutorRouter(message, a2a)

    record = type("Record", (), {"meta": {}})()
    await router.execute(record)

    assert message.executed is True
    assert a2a.executed is False
