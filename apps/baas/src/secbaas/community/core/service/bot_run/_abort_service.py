"""Unified Bot run cancellation: by bot/session or by exact run ID."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from secbaas.community.api.bot_runtime import BotRunAbortResult
from secbaas.community.core.repository.bot_run import (
    TERMINAL_STATUSES,
    BotRunRepository,
)
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRepository
from secbaas.community.logger import get_logger

if TYPE_CHECKING:
    from secbaas.community.core.service.distributed_lock import DistributedLockService

    from ._worker import EngineAbortNotifier

logger = get_logger("core-bot-run")


class DefaultBotRunAbortService:
    """Cancel runs either for one ``(bot_id, session_id)`` pair or by exact run ID.

    Both entry points share one durable state machine (``_abort_run``): mark the
    run ``ABORTED``, best-effort notify the engine, then publish the
    cross-instance cancellation signal. In-process execution is not cancelled
    here; owners notice the signal by polling the run row / queue row, so the
    same path works on this instance and on any other. Callers validate
    ownership before delegating and map ``had_terminal`` to their own transport
    error.
    """

    def __init__(
        self,
        *,
        run_repository: BotRunRepository,
        queue_repository: BotRunQueueRepository,
        lock_service: DistributedLockService,
        engine_abort_notifier: EngineAbortNotifier | None = None,
        lock_holder: str = "bot-run-abort-service",
    ) -> None:
        self._run_repository = run_repository
        self._queue = queue_repository
        self._lock_service = lock_service
        self._engine_abort_notifier = engine_abort_notifier
        self._lock_holder = lock_holder
        self._abort_locks: WeakValueDictionary[str, asyncio.Lock] = (
            WeakValueDictionary()
        )

    async def abort_by_session_id(
        self, bot_id: str, session_id: str
    ) -> BotRunAbortResult:
        """Cancel RUNNING runs of ``bot_id`` within ``session_id``.

        Runs are located through queue work items, so unclaimed PENDING items are
        left to the timeout scan and runs without a queue row are not matched;
        use ``abort_by_run_id`` for those. Empty inputs and unknown bot/session
        combinations are best-effort no-ops.
        """
        if not session_id or not bot_id:
            return BotRunAbortResult(aborted=False, aborted_run_ids=[])

        records = self._queue.find_running_by_bot_session(session_id, bot_id)
        if not records:
            terminals = self._queue.find_terminal_by_bot_session(session_id, bot_id)
            return BotRunAbortResult(
                aborted=False, aborted_run_ids=[], had_terminal=bool(terminals)
            )

        aborted_run_ids: list[str] = []
        for record in records:
            await self._abort_run(record.run_id)
            run = self._run_repository.get_by_run_id(record.run_id)
            if run is not None and run.status == "ABORTED":
                aborted_run_ids.append(record.run_id)
        logger.info(
            "[bot_run.abort] session_id=%s bot_id=%s aborted_run_ids=%s",
            session_id,
            bot_id,
            aborted_run_ids,
        )
        return BotRunAbortResult(
            aborted=bool(aborted_run_ids), aborted_run_ids=aborted_run_ids
        )

    async def abort_by_run_id(self, bot_id: str, run_id: str) -> BotRunAbortResult:
        """Cancel exactly one run of ``bot_id``, with or without a queue row.

        PENDING and RUNNING are both eligible, so a run still waiting for a
        concurrency slot never reaches the engine. An ``ABORTED`` run whose
        cancellation was interrupted before dispatch is resumed; any other
        terminal run is reported through ``had_terminal`` without side effects.

        Raises:
            KeyError: The run is unknown or belongs to another bot.
        """
        run = self._run_repository.get_by_run_id(run_id)
        if run is None or run.bot_id != bot_id:
            raise KeyError(run_id)
        dispatched = bool((run.result_extra or {}).get("abort_dispatched"))
        if run.status in TERMINAL_STATUSES and (run.status != "ABORTED" or dispatched):
            return BotRunAbortResult(
                aborted=False, aborted_run_ids=[], had_terminal=True
            )

        await self._abort_run(run_id)
        settled = self._run_repository.get_by_run_id(run_id)
        aborted = settled is not None and settled.status == "ABORTED"
        logger.info(
            "[bot_run.abort] run_id=%s bot_id=%s aborted=%s", run_id, bot_id, aborted
        )
        return BotRunAbortResult(
            aborted=aborted, aborted_run_ids=[run_id] if aborted else []
        )

    async def _abort_run(self, run_id: str) -> None:
        """Resume incomplete cancellation; fence concurrent engine notifications."""
        fence = self._abort_locks.setdefault(run_id, asyncio.Lock())
        async with fence:
            with self._lock_service.try_lock(
                lock_name=f"bot-run-abort:{run_id}",
                lock_holder=self._lock_holder,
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
