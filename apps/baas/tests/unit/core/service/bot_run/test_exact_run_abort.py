"""Exact run cancellation across durable queue and local dispatch paths."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.bot_runtime import BotChatExecutionError
from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.service.bot_run._chat_failure import (
    BOT_RUN_ABORTED_ERROR_CODE,
    ChatFailure,
)
from secbaas.community.core.service.bot_run._run_outcome import (
    StreamRunOutcomeTracker,
    record_run_failure,
    resolve_terminal_failure,
)
from secbaas.community.core.service.bot_run._task_message_dispatcher import (
    TaskMessageDispatcher,
)

from .test_worker import (
    _CompletingExecutor,
    _worker,
)
from .test_worker import (
    _mock_db_manager as _mock_db_manager,
)
from .test_worker import (
    db as db,
)
from .test_worker import (
    queue as queue,
)
from .test_worker import (
    repo as repo,
)
from .test_worker_abort import (
    _abort_service,
    _insert_with_session,
    _poll_dispatcher_owner,
    _poll_queue_owner,
)


async def anext_all(agen):
    return [chunk async for chunk in agen]


@pytest.mark.parametrize(
    "remote,caller", [(False, False), (True, False), (False, True)]
)
async def test_eval_stream_observes_abort_without_an_engine_notification(
    repo, queue, remote, caller, monkeypatch
):
    from secbaas.community.api.bot_runtime import BotBindingInfo
    from secbaas.community.api.eval_env import EvalEnvContext
    from secbaas.community.core.service.bot_run import _stream_disconnect

    monkeypatch.setattr(_stream_disconnect, "ABORT_POLL_SECONDS", 0)
    started = asyncio.Event()
    closed = asyncio.Event()

    async def send(**kwargs):
        try:
            yield StreamChunk(type="delta", content="first")
            started.set()
            if remote:
                await asyncio.Event().wait()
            yield StreamChunk(type="delta", content="late")
        finally:
            closed.set()

    repo.insert_run(
        run_id="eval",
        bot_id="bot",
        api_key_prefix="key",
        message_long="m",
        metadata={"session_id": "shared", **EvalEnvContext("eval").to_metadata()},
    )
    dispatcher = TaskMessageDispatcher(repo)
    service = _abort_service(
        _worker(queue, repo, _CompletingExecutor(repo)),
        engine_abort_notifier=None if remote else AsyncMock(),
    )
    stream = dispatcher.dispatch_send_stream(
        bot_service=MagicMock(send_message_stream=send),
        run_id="eval",
        session_id="shared",
        message="hi",
        binding_info=BotBindingInfo("bot", "owner", device_provider="caller")
        if caller
        else BotBindingInfo("bot", "owner", binding_id=1, device_id="BOT-a"),
        run_metadata={"session_id": "shared", **EvalEnvContext("eval").to_metadata()},
        timeout=30,
    )
    assert (await anext(stream)).content == "first"
    pending = None
    if remote:
        pending = asyncio.create_task(anext(stream, None))
        await asyncio.wait_for(started.wait(), 2)
    outcome = await service.abort_by_run_id("bot", "eval")
    assert outcome.aborted
    chunk = await asyncio.wait_for(pending if remote else anext(stream, None), 3)
    assert chunk is None or chunk.type == "aborted"
    await stream.aclose()
    await asyncio.wait_for(closed.wait(), 1)
    assert repo.get_by_run_id("eval").status == "ABORTED"


@pytest.mark.parametrize("status", ["PENDING", "RUNNING"])
async def test_exact_queue_abort_preserves_sibling_and_terminal(repo, queue, status):
    target = _insert_with_session(repo, queue, "bot", "shared-session")
    sibling = _insert_with_session(repo, queue, "bot", "shared-session")
    repo.update_status(target, status)
    notifier = AsyncMock(side_effect=RuntimeError("engine unavailable"))
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    await _abort_service(worker)._abort_run(target)
    await _abort_service(worker)._abort_run(target)
    assert repo.get_by_run_id(target).status == "ABORTED"
    assert queue.get_by_run_id(target).status == "DONE"
    assert queue.is_abort_requested(target)
    assert repo.get_by_run_id(sibling).status == "PENDING"
    assert queue.get_by_run_id(sibling).status == "PENDING"
    # Pending work must not send a session-scoped engine abort.
    assert notifier.await_count == (1 if status == "RUNNING" else 0)
    assert repo.mark_running(target) is False
    repo.update_result(target, "late completion", None)
    repo.update_error(target, "late error")
    repo.update_timeout(target, "late timeout")
    assert repo.get_by_run_id(target).status == "ABORTED"


async def test_exact_abort_cancels_queue_owner(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "session")
    queue.claim_pending_by_bot("bot", "worker-1")
    task = asyncio.create_task(asyncio.Event().wait())
    worker = _worker(queue, repo, _CompletingExecutor(repo))
    worker._running_tasks[target] = task
    await _abort_service(worker)._abort_run(target)
    await _poll_queue_owner(worker, target, task)
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize("request_type", ["send", "inject"])
async def test_nonqueue_abort_cancels_exact_task(repo, queue, request_type):
    repo.insert_run(
        run_id="local",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    repo.insert_run(
        run_id="sibling",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="other",
        metadata={"session_id": "shared"},
    )
    started = asyncio.Event()

    async def block(**kwargs):
        started.set()
        await asyncio.Event().wait()

    bot_service = MagicMock(
        send_message=AsyncMock(side_effect=block),
        inject_message=AsyncMock(side_effect=block),
    )
    dispatcher = TaskMessageDispatcher(repo)
    method = (
        dispatcher.dispatch_send
        if request_type == "send"
        else dispatcher.dispatch_inject
    )
    kwargs = {"timeout": 30} if request_type == "send" else {}
    await method(
        bot_service=bot_service,
        run_id="local",
        session_id="shared",
        message="hello",
        binding_info=MagicMock(),
        **kwargs,
    )
    await started.wait()
    task = dispatcher._tasks["local"]
    worker = _worker(queue, repo, _CompletingExecutor(repo))
    service = _abort_service(worker)
    await service.abort_by_run_id("bot", "local")
    # No in-process fast path: the owner's DB watcher cancels the task.
    await _poll_dispatcher_owner(dispatcher, "local", task)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), 3)
    await asyncio.sleep(0)
    assert repo.get_by_run_id("local").status == "ABORTED"
    assert repo.get_by_run_id("sibling").status == "PENDING"
    assert dispatcher._tasks == {}


async def test_exact_abort_propagates_persistence_failure(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "session")
    worker = _worker(queue, repo, _CompletingExecutor(repo))
    repo.begin_abort = MagicMock(side_effect=RuntimeError("write failed"))
    with pytest.raises(RuntimeError, match="write failed"):
        await _abort_service(worker)._abort_run(target)
    assert queue.get_by_run_id(target).status == "PENDING"


def test_engine_abort_outcome_is_not_completion():
    repository = MagicMock()
    record_run_failure(
        repository,
        "run",
        BotChatExecutionError(
            "cancelled",
            chat_error_code=BOT_RUN_ABORTED_ERROR_CODE,
            aborted=True,
        ),
    )
    repository.update_aborted.assert_called_once_with("run", "cancelled")
    tracker = StreamRunOutcomeTracker()
    tracker.observe(StreamChunk(type="aborted", content="cancelled"))
    tracker.finalize(repository, "stream", extra=None)
    repository.update_aborted.assert_called_with("stream", "cancelled")
    repository.update_result.assert_not_called()


async def test_bot_claim_lock_prevents_overlapping_claims(repo, queue):
    """A second claimant cannot enter count/update while the Bot lock is held."""
    from contextlib import contextmanager
    from types import SimpleNamespace

    target = _insert_with_session(repo, queue, "bot-1", "session")
    held = {"bot-run-claim:bot-1"}
    entered = []

    class Locks:
        @contextmanager
        def try_lock(self, *, lock_name, **kwargs):
            acquired = lock_name not in held
            if acquired:
                held.add(lock_name)
            try:
                yield SimpleNamespace(acquired=acquired)
            finally:
                if acquired:
                    held.remove(lock_name)

    original_claim = queue.claim_pending_by_bot

    def guarded_claim(*args, **kwargs):
        assert "bot-run-claim:bot-1" in held
        entered.append(args)
        return original_claim(*args, **kwargs)

    queue.claim_pending_by_bot = guarded_claim
    worker = _worker(queue, repo, _CompletingExecutor(repo), lock_service=Locks())
    assert await worker._tick() == 0
    assert entered == []
    assert queue.get_by_run_id(target).status == "PENDING"
    held.clear()
    assert await worker._tick() == 1
    assert queue.get_by_run_id(target).status == "RUNNING"
    await asyncio.gather(*worker._running_tasks.values())
    assert queue.get_by_run_id(target).status == "DONE"


async def test_pending_local_abort_never_calls_engine(repo, queue):
    repo.insert_run(
        run_id="pending",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    bot_service = MagicMock(send_message=AsyncMock())
    dispatcher = TaskMessageDispatcher(repo)
    await dispatcher.dispatch_send(
        bot_service=bot_service,
        run_id="pending",
        session_id="shared",
        message="hello",
        binding_info=MagicMock(),
        timeout=30,
    )
    task = dispatcher._tasks["pending"]
    notifier = AsyncMock()
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    service = _abort_service(worker)
    await service.abort_by_run_id("bot", "pending")
    await _poll_dispatcher_owner(dispatcher, "pending", task)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert repo.get_by_run_id("pending").status == "ABORTED"
    bot_service.send_message.assert_not_awaited()
    notifier.assert_not_awaited()


async def test_aborted_stream_stops_and_nonstream_returns_failure():
    from secbaas.community.core.service.bot_run._async_chat_client import (
        AsyncChatClient,
    )
    from secbaas.community.core.service.bot_run._session_state import SessionState

    state = SessionState()
    state.state = "aborted"
    state.terminal_failure = ChatFailure(
        category="aborted",
        message="aborted",
        error_code=BOT_RUN_ABORTED_ERROR_CODE,
    )
    failure = resolve_terminal_failure(state, "session")
    assert failure is not None
    assert failure.category == "aborted"
    assert failure.error_code == BOT_RUN_ABORTED_ERROR_CODE
    chunks = asyncio.Queue()
    chunks.put_nowait(StreamChunk(type="aborted", content="stopped"))
    chunks.put_nowait(StreamChunk(type="final", content="late"))
    result = [chunk async for chunk in AsyncChatClient._drain_stream_queue(chunks, 1)]
    assert [chunk.type for chunk in result] == ["aborted"]
    assert chunks.qsize() == 1


async def test_direct_stream_stops_after_explicit_abort(repo, queue, monkeypatch):
    """A silent engine never yields the next chunk; the abort poll ends the stream."""
    from secbaas.community.core.service.bot_run import _stream_disconnect

    repo.insert_run(
        run_id="stream",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    assert repo.mark_running("stream")
    monkeypatch.setattr(_stream_disconnect, "ABORT_POLL_SECONDS", 0)
    closed = asyncio.Event()

    async def engine_stream(**kwargs):
        try:
            yield StreamChunk(type="message", content="one")
            # Another instance cancels the run while the engine goes silent.
            repo.begin_abort("stream", "aborted by owner")
            repo.mark_abort_dispatched("stream")
            await asyncio.Event().wait()
        finally:
            closed.set()

    dispatcher = TaskMessageDispatcher(repo)
    chunks = [
        chunk
        async for chunk in dispatcher.dispatch_send_stream(
            bot_service=SimpleNamespace(send_message_stream=engine_stream),
            run_id="stream",
            session_id="shared",
            message="hello",
            binding_info=MagicMock(),
            timeout=30,
        )
    ]

    # The aborted run ends with a terminal chunk, like engine-reported aborts.
    assert [chunk.type for chunk in chunks] == ["message", "aborted"]
    assert closed.is_set()
    assert repo.get_by_run_id("stream").status == "ABORTED"


async def test_direct_stream_aborts_while_engine_is_silent(repo, queue, monkeypatch):
    """Abort is noticed even when the engine has not produced any chunk yet."""
    from secbaas.community.core.service.bot_run import _stream_disconnect

    repo.insert_run(
        run_id="stream",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    assert repo.mark_running("stream")
    monkeypatch.setattr(_stream_disconnect, "ABORT_POLL_SECONDS", 0)
    started = asyncio.Event()

    async def engine_stream(**kwargs):
        started.set()
        await asyncio.Event().wait()
        yield StreamChunk(type="final", content="never")

    dispatcher = TaskMessageDispatcher(repo)
    consume = asyncio.create_task(
        anext_all(
            dispatcher.dispatch_send_stream(
                bot_service=SimpleNamespace(send_message_stream=engine_stream),
                run_id="stream",
                session_id="shared",
                message="hello",
                binding_info=MagicMock(),
                timeout=30,
            )
        )
    )
    await asyncio.wait_for(started.wait(), 2)
    repo.begin_abort("stream", "aborted by owner")
    repo.mark_abort_dispatched("stream")

    chunks = await asyncio.wait_for(consume, 2)

    assert [chunk.type for chunk in chunks] == ["aborted"]
    assert repo.get_by_run_id("stream").status == "ABORTED"


async def test_direct_stream_aborts_while_engine_keeps_streaming(
    repo, queue, monkeypatch
):
    """A busy engine must not starve the poll; chunks produced after the abort are dropped."""
    from secbaas.community.core.service.bot_run import _stream_disconnect

    repo.insert_run(
        run_id="stream",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    assert repo.mark_running("stream")
    monkeypatch.setattr(_stream_disconnect, "ABORT_POLL_SECONDS", 0)

    async def engine_stream(**kwargs):
        yield StreamChunk(type="message", content="one")
        repo.begin_abort("stream", "aborted by owner")
        repo.mark_abort_dispatched("stream")
        for i in range(5):
            yield StreamChunk(type="message", content=f"late-{i}")
            await asyncio.sleep(0)

    dispatcher = TaskMessageDispatcher(repo)
    chunks = await anext_all(
        dispatcher.dispatch_send_stream(
            bot_service=SimpleNamespace(send_message_stream=engine_stream),
            run_id="stream",
            session_id="shared",
            message="hello",
            binding_info=MagicMock(),
            timeout=30,
        )
    )

    assert [chunk.type for chunk in chunks] == ["message", "aborted"]
    assert repo.get_by_run_id("stream").status == "ABORTED"


@pytest.mark.parametrize("mode", ["send", "inject", "stream"])
async def test_default_dispatcher_skips_engine_when_conditional_running_transition_fails(
    repo, mode
):
    run_id = f"aborted-{mode}"
    repo.insert_run(
        run_id=run_id,
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    repo.begin_abort(run_id, reason="aborted by peer replica")
    assert repo.get_by_run_id(run_id).status == "ABORTED"

    async def _fail_stream(**_kwargs):
        raise AssertionError("send_message_stream must not run after ABORTED")
        yield  # pragma: no cover

    bot_service = MagicMock(
        send_message=AsyncMock(),
        inject_message=AsyncMock(),
        send_message_stream=MagicMock(side_effect=_fail_stream),
    )
    dispatcher = TaskMessageDispatcher(repo)

    if mode == "send":
        await dispatcher._execute_send_message(
            bot_service=bot_service,
            run_id=run_id,
            session_id="shared",
            message="hello",
            binding_info=MagicMock(),
            timeout=30,
        )
        bot_service.send_message.assert_not_awaited()
    elif mode == "inject":
        await dispatcher._execute_inject_message(
            bot_service=bot_service,
            run_id=run_id,
            session_id="shared",
            message="hello",
            binding_info=MagicMock(),
        )
        bot_service.inject_message.assert_not_awaited()
    else:
        chunks = [
            chunk
            async for chunk in dispatcher.dispatch_send_stream(
                bot_service=bot_service,
                run_id=run_id,
                session_id="shared",
                message="hello",
                binding_info=MagicMock(),
                timeout=30,
            )
        ]
        assert chunks == []
        bot_service.send_message_stream.assert_not_called()

    assert repo.get_by_run_id(run_id).status == "ABORTED"
