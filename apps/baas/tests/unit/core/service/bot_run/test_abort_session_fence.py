"""Engine abort dispatch must finish while the old execution owns the session."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.core.service.bot_run._executor import (
    RequeuedToPendingError,
    SerializingExecutor,
)
from secbaas.community.core.service.bot_run._task_message_dispatcher import (
    TaskMessageDispatcher,
)

from .test_worker import _CompletingExecutor, _worker
from .test_worker import _mock_db_manager as _mock_db_manager
from .test_worker import db as db
from .test_worker import queue as queue
from .test_worker import repo as repo
from .test_worker_abort import (
    _abort_service,
    _insert_with_session,
    _poll_dispatcher_owner,
    _poll_queue_owner,
)


@pytest.mark.parametrize("entrypoint", ["exact", "session", "poll"])
@pytest.mark.parametrize("notify_fails", [False, True])
async def test_queue_abort_keeps_session_locked_until_engine_dispatch(
    repo, queue, entrypoint, notify_fails
):
    target = _insert_with_session(repo, queue, "bot", "shared")
    successor = _insert_with_session(repo, queue, "bot", "shared")
    record = queue.claim_pending_by_bot("bot", "worker-1")
    assert record.run_id == target
    repo.update_status(target, "RUNNING")
    started, notifying, dispatched = asyncio.Event(), asyncio.Event(), asyncio.Event()
    held = set()
    order = []

    class Locks:
        @contextmanager
        def try_lock(self, lock_name, **kwargs):
            acquired = lock_name not in held
            if acquired:
                held.add(lock_name)
            try:
                yield SimpleNamespace(acquired=acquired)
            finally:
                if acquired:
                    held.discard(lock_name)

        def force_unlock(self, name):
            held.discard(name)

    async def execute(record):
        if record.run_id == target:
            started.set()
            await asyncio.Event().wait()
        else:
            order.append("successor")

    async def notify(session_id, run_id):
        notifying.set()
        await dispatched.wait()
        order.append("engine-abort")
        if notify_fails:
            raise RuntimeError("engine unavailable")

    executor = SerializingExecutor(SimpleNamespace(execute=execute), Locks())
    task = asyncio.create_task(executor.execute(record))
    await started.wait()
    worker = _worker(queue, repo, executor, engine_abort_notifier=notify)
    worker._running_tasks[target] = task
    # One service instance, as in production: its per-run fence serializes repeats.
    service = _abort_service(worker)
    if entrypoint == "exact":
        abort = asyncio.create_task(service._abort_run(target))
    elif entrypoint == "session":
        abort = asyncio.create_task(service.abort_by_session_id("bot", "shared"))
    else:
        worker._config.abort_poll_interval_seconds = 0
        queue.request_abort(target)
        abort = asyncio.create_task(worker._abort_poll_loop(record, task))
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        repeat = None
        if entrypoint == "exact":
            repeat = asyncio.create_task(service._abort_run(target))
        elif entrypoint == "session":
            repeat = asyncio.create_task(service.abort_by_session_id("bot", "shared"))
        await asyncio.sleep(0)  # Give any premature cancellation its turn.
        with pytest.raises(RequeuedToPendingError):
            await executor.execute(queue.get_by_run_id(successor))
        dispatched.set()
        await asyncio.wait_for(abort, 2)
        if repeat is not None:
            await asyncio.wait_for(repeat, 2)
        # The owner notices the published abort through its queue poller.
        await _poll_queue_owner(worker, target, task)
        with pytest.raises(asyncio.CancelledError):
            await task
        await executor.execute(queue.get_by_run_id(successor))
        assert order == ["engine-abort", "successor"]
    finally:
        dispatched.set()
        task.cancel()
        await asyncio.gather(task, abort, return_exceptions=True)


async def test_dispatcher_poll_waits_for_engine_abort_before_releasing_session(
    repo, queue
):
    repo.insert_run(
        run_id="target",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    started, notifying, dispatched = asyncio.Event(), asyncio.Event(), asyncio.Event()
    reservation = asyncio.Lock()

    async def send(**kwargs):
        async with reservation:
            started.set()
            await asyncio.Event().wait()

    async def notify(session_id, run_id):
        notifying.set()
        await dispatched.wait()

    dispatcher = TaskMessageDispatcher(repo)
    await dispatcher.dispatch_send(
        bot_service=MagicMock(send_message=AsyncMock(side_effect=send)),
        run_id="target",
        session_id="shared",
        message="hello",
        binding_info=MagicMock(),
        timeout=30,
    )
    await started.wait()
    task = dispatcher._tasks["target"]
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notify
    )
    service = _abort_service(worker)
    abort = asyncio.create_task(service.abort_by_run_id("bot", "target"))
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        # Force a cross-instance polling turn while the engine notifier is blocked.
        # A repeated API request must not publish completion of the first abort.
        repeat = asyncio.create_task(service.abort_by_run_id("bot", "target"))
        poll = asyncio.create_task(dispatcher._watch_abort("target", task))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert reservation.locked()
        assert not task.done()
        dispatched.set()
        await asyncio.wait_for(abort, 2)
        await asyncio.wait_for(repeat, 2)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not reservation.locked()
    finally:
        dispatched.set()
        task.cancel()
        poll.cancel()
        await asyncio.gather(task, abort, poll, return_exceptions=True)


@pytest.mark.parametrize("status", ["PENDING", "RUNNING", "ABORTED", "COMPLETED"])
def test_abort_dispatch_marker_preserves_session_and_terminal_status(repo, status):
    repo.insert_run(
        run_id="marker",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata=None,
    )
    repo.update_session_id("marker", "shared")
    repo.update_status("marker", status)
    repo.mark_abort_dispatched("marker")
    repo.mark_abort_dispatched("marker")
    run = repo.get_by_run_id("marker")
    assert run.status == status
    assert run.result_extra == (
        {"session_id": "shared", "abort_dispatched": True}
        if status == "ABORTED"
        else {"session_id": "shared"}
    )
    repo.mark_abort_dispatched("missing")


async def test_queue_poller_does_not_repeat_a_dispatched_engine_abort(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "shared")
    record = queue.claim_pending_by_bot("bot", "worker-1")
    repo.update_aborted(target, "owner abort")
    repo.mark_abort_dispatched(target)
    queue.request_abort(target)
    task = asyncio.create_task(asyncio.Event().wait())
    notifier = AsyncMock()
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    worker._config.abort_poll_interval_seconds = 0
    await worker._abort_poll_loop(record, task)
    with pytest.raises(asyncio.CancelledError):
        await task
    notifier.assert_not_awaited()


@pytest.mark.parametrize(
    "failure", ["mark_abort_dispatched", "request_abort", "force_done"]
)
@pytest.mark.parametrize("running", [False, True], ids=["pending", "running"])
async def test_exact_abort_retry_recovers_interrupted_signalling(
    repo, queue, monkeypatch, failure, running
):
    target = _insert_with_session(repo, queue, "bot", "shared")
    if running:
        queue.claim_pending_by_bot("bot", "worker-1")
        repo.update_status(target, "RUNNING")
    notifier = AsyncMock()
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    task = asyncio.create_task(asyncio.Event().wait())
    worker._running_tasks[target] = task
    owner = repo if failure == "mark_abort_dispatched" else queue
    original = getattr(owner, failure)
    calls = 0

    def fail_once(run_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("transient persistence failure")
        return original(run_id)

    monkeypatch.setattr(owner, failure, fail_once)
    try:
        with pytest.raises(RuntimeError, match="transient persistence failure"):
            await _abort_service(worker)._abort_run(target)
        assert repo.get_by_run_id(target).status == "ABORTED"
        assert not task.done()
        await _abort_service(worker)._abort_run(target)
        await _poll_queue_owner(worker, target, task)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert repo.get_by_run_id(target).result_extra["abort_dispatched"] is True
        assert queue.is_abort_requested(target)
        assert queue.get_by_run_id(target).status == "DONE"
        assert notifier.await_count == int(running) * (
            2 if failure == "mark_abort_dispatched" else 1
        )
        await _abort_service(worker)._abort_run(target)
        assert notifier.await_count == int(running) * (
            2 if failure == "mark_abort_dispatched" else 1
        )
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_dispatcher_abort_retry_recovers_missing_dispatch_marker(
    repo, queue, monkeypatch
):
    repo.insert_run(
        run_id="retry",
        bot_id="bot",
        api_key_prefix="dummy",
        message_long="hello",
        metadata={"session_id": "shared"},
    )
    repo.update_status("retry", "RUNNING")
    dispatcher = TaskMessageDispatcher(repo)
    task = asyncio.create_task(asyncio.Event().wait())
    dispatcher._tasks["retry"] = task
    notifier = AsyncMock()
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    service = _abort_service(worker)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                repo,
                "mark_abort_dispatched",
                MagicMock(side_effect=RuntimeError("storage")),
            )
            with pytest.raises(RuntimeError, match="storage"):
                await service.abort_by_run_id("bot", "retry")
        # The DB watcher withholds cancellation until the dispatch marker exists.
        assert not task.done()
        await service.abort_by_run_id("bot", "retry")
        await _poll_dispatcher_owner(dispatcher, "retry", task)
        with pytest.raises(asyncio.CancelledError):
            await task
        assert repo.get_by_run_id("retry").result_extra["abort_dispatched"] is True
        assert notifier.await_count == 2
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_exact_abort_fences_another_worker_until_dispatch_finishes(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "shared")
    queue.claim_pending_by_bot("bot", "owner")
    repo.update_status(target, "RUNNING")
    notifying, dispatched = asyncio.Event(), asyncio.Event()
    held = set()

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
                    held.discard(lock_name)

    async def notify(session_id, run_id):
        notifying.set()
        await dispatched.wait()

    locks = Locks()
    first = _worker(
        queue,
        repo,
        _CompletingExecutor(repo),
        lock_service=locks,
        worker_id="first",
        engine_abort_notifier=notify,
    )
    second = _worker(
        queue,
        repo,
        _CompletingExecutor(repo),
        lock_service=locks,
        worker_id="second",
        engine_abort_notifier=AsyncMock(),
    )
    abort = asyncio.create_task(_abort_service(first)._abort_run(target))
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        await _abort_service(second)._abort_run(target)
        assert not (repo.get_by_run_id(target).result_extra or {}).get(
            "abort_dispatched"
        )
        assert not queue.is_abort_requested(target)
        assert queue.get_by_run_id(target).status == "RUNNING"
        dispatched.set()
        await asyncio.wait_for(abort, 2)
        assert repo.get_by_run_id(target).result_extra["abort_dispatched"] is True
        assert not held
    finally:
        dispatched.set()
        await asyncio.gather(abort, return_exceptions=True)
