"""Engine abort dispatch must finish while the old execution owns the session."""

import asyncio
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.core.service.bot_run._abort_service import (
    DefaultBotRunAbortService,
)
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
from .test_worker_abort import _insert_with_session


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
        def try_lock(self, name, **kwargs):
            acquired = name not in held
            if acquired:
                held.add(name)
            try:
                yield SimpleNamespace(acquired=acquired)
            finally:
                if acquired:
                    held.discard(name)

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
    if entrypoint == "exact":
        abort = asyncio.create_task(worker.abort_run(target))
    elif entrypoint == "session":
        abort = asyncio.create_task(worker.abort_runs_by_session("shared", "bot"))
    else:
        worker._config.abort_poll_interval_seconds = 0
        queue.request_abort(target)
        abort = asyncio.create_task(worker._abort_poll_loop(record, task))
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        if entrypoint == "exact":
            await asyncio.wait_for(worker.abort_run(target), 2)
        elif entrypoint == "session":
            await asyncio.wait_for(worker.abort_runs_by_session("shared", "bot"), 2)
        await asyncio.sleep(0)  # Give any premature cancellation its turn.
        with pytest.raises(RequeuedToPendingError):
            await executor.execute(queue.get_by_run_id(successor))
        dispatched.set()
        await asyncio.wait_for(abort, 2)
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
    service = DefaultBotRunAbortService(worker, dispatcher.cancel_run)
    abort = asyncio.create_task(service.abort_run("target"))
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        # Force a cross-instance polling turn while the engine notifier is blocked.
        # A repeated API request must not publish completion of the first abort.
        await service.abort_run("target")
        poll = asyncio.create_task(dispatcher._watch_abort("target", task))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert reservation.locked()
        assert not task.done()
        dispatched.set()
        await asyncio.wait_for(abort, 2)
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
