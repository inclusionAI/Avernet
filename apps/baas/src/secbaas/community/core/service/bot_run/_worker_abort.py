"""Durable cancellation operations shared by the request worker."""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRepository
from secbaas.community.logger import get_logger

from ._internal_protocols import AbortOutcome

if TYPE_CHECKING:
    from ._worker import EngineAbortNotifier

logger = get_logger("core-bot-run")


class BotRunCancellation:
    _run_repository: BotRunRepository
    _queue: BotRunQueueRepository
    _running_tasks: dict[str, asyncio.Task[None]]
    _worker_id: str
    _engine_abort_notifier: EngineAbortNotifier | None

    async def abort_run(self, run_id: str) -> None:
        """Cancel one PENDING/RUNNING run; persistence failures reach the caller."""
        run = self._run_repository.get_by_run_id(run_id)
        if run is None:
            raise KeyError(run_id)
        if run.status not in ("PENDING", "RUNNING", "ABORTED"):
            return
        self._run_repository.update_aborted(run_id, "aborted by owner")
        # Completion can win the conditional update; never cancel its successor.
        settled = self._run_repository.get_by_run_id(run_id)
        if settled is None or settled.status != "ABORTED":
            return
        record = self._queue.get_by_run_id(run_id)
        if record is not None:
            self._queue.request_abort(run_id)
            self._queue.force_done(run_id)
        task = self._running_tasks.get(run_id)
        if task is not None and not task.done():
            task.cancel()
        if self._engine_abort_notifier is not None and (
            run.status == "RUNNING"
            or (record is not None and record.status == "RUNNING")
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

    async def abort_runs_by_session(self, session_id: str, bot_id: str) -> AbortOutcome:
        """按 (bot_id, session_id) 维度取消目标 bot 的 RUNNING run。

        主动 abort 先落 ABORTED 再发出取消信号，顺序：
        1. ``run_repository.update_aborted(run_id, ...)`` 标 ABORTED（幂等：已终态时 no-op）；
        2. ``queue.request_abort(run_id)`` 写跨实例信号（持有该 run 的 Worker 通过
           ``_abort_poll_loop`` 轮询感知后 cancel 本机 task）；
        3. ``queue.force_done(run_id)`` 终结队列工作项（幂等）；
        4. 若 ``assigned_worker == 本 worker``，cancel 本机 ``_running_tasks[run_id]``；
        5. best-effort 通知 engine（``engine_abort_notifier``），失败仅记录日志。

        群聊多 bot 共享同一 ``session_id`` 时仅取消目标 bot 的 RUNNING run；PENDING
        不命中（由 ``_timeout_scan_once`` 超时路径兜底）。非本机 RUNNING run 无法本机
        cancel，由 force_done + engine 通知 + 对端超时/心跳兜底（与 timeout 同构）。
        ``update_error`` 与 ``force_done`` 均幂等，abort 与 timeout 并发争抢同一 run
        时靠幂等收敛到同一终态（R1）。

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
            run_id = record.run_id
            # 1. 写终态（ABORTED）—— update_aborted 仅在 PENDING/RUNNING 时生效，已终态 no-op
            try:
                self._run_repository.update_aborted(run_id, "aborted by chat.abort")
            except Exception as e:
                logger.error(
                    "[BotRequestWorker] abort update_aborted failed run_id=%s: %s",
                    run_id,
                    e,
                    exc_info=True,
                )
            # 2. 写跨实例 abort 信号（持有该 run 的 Worker 轮询感知后 cancel 本机 task）
            with contextlib.suppress(Exception):
                self._queue.request_abort(run_id)
            # 3. force_done 终结队列工作项（幂等）
            with contextlib.suppress(Exception):
                self._queue.force_done(run_id)
            # 4. cancel 本机正在执行的 task
            if record.assigned_worker == self._worker_id:
                running_task = self._running_tasks.get(run_id)
                if running_task is not None and not running_task.done():
                    running_task.cancel()
                    logger.info(
                        "[BotRequestWorker] abort cancelled local task run_id=%s",
                        run_id,
                    )
            aborted_run_ids.append(run_id)
            logger.info(
                "[BotRequestWorker] abort run_id=%s session_id=%s bot_id=%s "
                "status=%s worker=%s marked aborted+force_done",
                run_id,
                session_id,
                bot_id,
                record.status,
                record.assigned_worker,
            )

        # 5. best-effort 通知 engine（一次 维度通知，run_id 取首个）
        if self._engine_abort_notifier is not None and aborted_run_ids:
            try:
                await self._engine_abort_notifier(session_id, aborted_run_ids[0])
            except Exception as e:
                logger.warning(
                    "[BotRequestWorker] abort engine notify failed session_id=%s "
                    "bot_id=%s: %s",
                    session_id,
                    bot_id,
                    e,
                    exc_info=True,
                )

        return AbortOutcome(aborted_run_ids=aborted_run_ids, had_terminal=False)
