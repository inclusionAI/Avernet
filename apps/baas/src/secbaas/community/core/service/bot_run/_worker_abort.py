"""Durable cancellation operations shared by the request worker."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from secbaas.community.core.repository.bot_run import (
    TERMINAL_STATUSES,
    BotRunRepository,
)
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRepository
from secbaas.community.logger import get_logger

from ._internal_protocols import AbortOutcome

if TYPE_CHECKING:
    from secbaas.community.core.service.distributed_lock import DistributedLockService

    from ._worker import EngineAbortNotifier

logger = get_logger("core-bot-run")


class BotRunCancellation:
    _run_repository: BotRunRepository
    _queue: BotRunQueueRepository
    _running_tasks: dict[str, asyncio.Task[None]]
    _worker_id: str
    _abort_locks: WeakValueDictionary[str, asyncio.Lock]
    _lock_service: DistributedLockService
    _engine_abort_notifier: EngineAbortNotifier | None

    async def abort_run(self, run_id: str) -> None:
        """Resume incomplete cancellation; fence concurrent engine notifications."""
        fence = self._abort_locks.setdefault(run_id, asyncio.Lock())
        async with fence:
            with self._lock_service.try_lock(
                lock_name=f"bot-run-abort:{run_id}",
                lock_holder=self._worker_id,
                expire_seconds=30,
                block=False,
            ) as lock:
                if lock.acquired:
                    await self._finish_abort(run_id)

    async def _finish_abort(self, run_id: str) -> None:
        # Durable execution ownership survives an interrupted ABORTED transition.
        run = self._run_repository.get_by_run_id(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status not in ("PENDING", "RUNNING", "ABORTED"):
            return
        if run.status != "ABORTED":
            self._run_repository.begin_abort(run_id, "aborted by owner")
        # Completion can win the conditional update; never cancel its successor.
        settled = self._run_repository.get_by_run_id(run_id)
        if settled is None or settled.status != "ABORTED":
            return
        record = self._queue.get_by_run_id(run_id)
        dispatched = bool((settled.result_extra or {}).get("abort_dispatched"))
        if (
            not dispatched
            and (settled.result_extra or {}).get("abort_requires_engine", False)
            and self._engine_abort_notifier is not None
        ):
            metadata = run.metadata or {}
            extra = run.result_extra or {}
            session_id = extra.get("session_id") or metadata.get("session_id", "")
            if record is not None:
                session_id = session_id or record.session_id or ""
            try:
                await self._engine_abort_notifier(session_id, run_id)
            except Exception:
                logger.warning("engine abort failed run_id=%s", run_id, exc_info=True)

        # Publish cancellation only after dispatch: both owner pollers and the
        # non-queue dispatcher must keep the old session reservation until then.
        if not dispatched:
            self._run_repository.mark_abort_dispatched(run_id)
        if record is not None:
            self._queue.request_abort(run_id)
            self._queue.force_done(run_id)
        task = self._running_tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()

    async def abort_runs_by_session(self, session_id: str, bot_id: str) -> AbortOutcome:
        """按 (bot_id, session_id) 维度取消目标 bot 的 RUNNING run。

        先持久化 ABORTED，再 best-effort 派发 engine abort，最后发布跨实例取消
        信号并 cancel 本机执行。执行任务在派发期间继续持有 session 锁，避免迟到的
        session-scoped abort 取消后续请求。派发完成标记不代表 engine 已停止。
        群聊仅命中目标 bot 的队列 RUNNING 项；未认领的 PENDING 项不动。

        Returns:
            AbortOutcome: 被取消的 run_id 列表，以及目标 bot 在该 session 下是否存在
            已终结记录（用于 410 vs 200 判定，维度收窄到该 bot）。
        """
        if not session_id or not bot_id:
            return AbortOutcome(aborted_run_ids=[], had_terminal=False)

        records = self._queue.find_running_by_bot_session(session_id, bot_id)
        if not records:
            terminals = self._queue.find_terminal_by_bot_session(session_id, bot_id)
            return AbortOutcome(aborted_run_ids=[], had_terminal=bool(terminals))

        aborted_run_ids: list[str] = []
        for record in records:
            await self.abort_run(record.run_id)
            run = self._run_repository.get_by_run_id(record.run_id)
            if run is not None and run.status == "ABORTED":
                aborted_run_ids.append(record.run_id)
        return AbortOutcome(aborted_run_ids=aborted_run_ids, had_terminal=False)

    async def abort_run_by_id(self, run_id: str) -> AbortOutcome:
        """按 run_id 取消单个 run，不依赖队列工作项。

        非队列 dispatcher 的 run 没有队列记录，``abort_runs_by_session`` 无法
        命中；本方法直接按 ``baas_bot_run`` 定位，PENDING / RUNNING 均可取消，
        复用 ``abort_run`` 完成持久化、引擎通知与取消信号发布。已终结的 run
        不产生副作用，仅通过 ``had_terminal`` 区分 410。

        Raises:
            KeyError: run_id 不存在。
        """
        run = self._run_repository.get_by_run_id(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status in TERMINAL_STATUSES:
            return AbortOutcome(aborted_run_ids=[], had_terminal=True)

        await self.abort_run(run_id)
        settled = self._run_repository.get_by_run_id(run_id)
        aborted = settled is not None and settled.status == "ABORTED"
        return AbortOutcome(
            aborted_run_ids=[run_id] if aborted else [], had_terminal=False
        )
