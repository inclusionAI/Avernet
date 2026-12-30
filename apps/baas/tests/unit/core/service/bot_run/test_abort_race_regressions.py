"""Cancellation ownership, interrupted notification and mixed-entrypoint races."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from .test_worker import _CompletingExecutor, _worker
from .test_worker import _mock_db_manager as _mock_db_manager
from .test_worker import db as db
from .test_worker import queue as queue
from .test_worker import repo as repo
from .test_worker_abort import _abort_service, _insert_with_session, _poll_queue_owner


async def test_claimed_waiter_abort_preserves_active_session_owner(repo, queue):
    active = _insert_with_session(repo, queue, "bot", "shared")
    waiting = _insert_with_session(repo, queue, "bot", "shared")
    queue.claim_pending_by_bot("bot", "worker-1")
    queue.claim_pending_by_bot("bot", "worker-1")
    repo.update_status(active, "RUNNING")
    completed = asyncio.Event()

    async def execute_active():
        await completed.wait()
        repo.update_result(active, "completed normally", None)

    active_task = asyncio.create_task(execute_active())
    waiting_task = asyncio.create_task(asyncio.Event().wait())
    notifier = AsyncMock(side_effect=lambda *_: active_task.cancel())
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    worker._running_tasks.update({active: active_task, waiting: waiting_task})
    try:
        await _abort_service(worker)._abort_run(waiting)
        await _poll_queue_owner(worker, waiting, waiting_task)
        notifier.assert_not_awaited()
        with pytest.raises(asyncio.CancelledError):
            await waiting_task
        assert repo.get_by_run_id(waiting).status == "ABORTED"
        assert queue.get_by_run_id(waiting).status == "DONE"
        completed.set()
        await active_task
        assert repo.get_by_run_id(active).status == "COMPLETED"
    finally:
        active_task.cancel()
        waiting_task.cancel()
        await asyncio.gather(active_task, waiting_task, return_exceptions=True)


async def test_interrupted_abort_retries_engine_notification_after_restart(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "shared")
    queue.claim_pending_by_bot("bot", "worker-1")
    repo.update_status(target, "RUNNING")
    notifying = asyncio.Event()

    async def interrupted_notify(*_):
        notifying.set()
        await asyncio.Event().wait()

    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=interrupted_notify
    )
    abort = asyncio.create_task(_abort_service(worker)._abort_run(target))
    await asyncio.wait_for(notifying.wait(), 2)
    abort.cancel()
    with pytest.raises(asyncio.CancelledError):
        await abort
    assert repo.get_by_run_id(target).status == "ABORTED"
    assert not (repo.get_by_run_id(target).result_extra or {}).get("abort_dispatched")
    notifier = AsyncMock()
    restarted = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    await _abort_service(restarted)._abort_run(target)
    notifier.assert_awaited_once_with("shared", target)
    assert repo.get_by_run_id(target).result_extra["abort_dispatched"] is True
    assert queue.get_by_run_id(target).status == "DONE"


async def test_session_and_exact_abort_share_notification_fence(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "shared")
    queue.claim_pending_by_bot("bot", "worker-1")
    repo.update_status(target, "RUNNING")
    notifying, release = asyncio.Event(), asyncio.Event()

    async def notify(*_):
        notifying.set()
        await release.wait()

    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notify
    )
    execution = asyncio.create_task(asyncio.Event().wait())
    worker._running_tasks[target] = execution
    service = _abort_service(worker)
    session_abort = asyncio.create_task(service.abort_by_session_id("bot", "shared"))
    exact_abort = None
    try:
        await asyncio.wait_for(notifying.wait(), 2)
        exact_abort = asyncio.create_task(service._abort_run(target))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not execution.done()
        assert not exact_abort.done()
        assert not (repo.get_by_run_id(target).result_extra or {}).get(
            "abort_dispatched"
        )
        release.set()
        await asyncio.gather(session_abort, exact_abort)
        await _poll_queue_owner(worker, target, execution)
        with pytest.raises(asyncio.CancelledError):
            await execution
        assert repo.get_by_run_id(target).result_extra["abort_dispatched"] is True
    finally:
        release.set()
        execution.cancel()
        await asyncio.gather(
            execution,
            session_abort,
            *([exact_abort] if exact_abort else []),
            return_exceptions=True,
        )


async def test_engine_reported_abort_never_notifies_a_successor(repo, queue):
    target = _insert_with_session(repo, queue, "bot", "shared")
    repo.update_status(target, "RUNNING")
    repo.update_aborted(target, "engine stopped this run")
    notifier = AsyncMock()
    worker = _worker(
        queue, repo, _CompletingExecutor(repo), engine_abort_notifier=notifier
    )
    await _abort_service(worker)._abort_run(target)
    notifier.assert_not_awaited()
    assert repo.get_by_run_id(target).result_extra["abort_dispatched"] is True
