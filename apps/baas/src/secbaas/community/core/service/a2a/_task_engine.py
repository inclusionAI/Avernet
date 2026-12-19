from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from secbaas.community.api.a2a import A2aTaskResult
from secbaas.community.core.repository.bot_run import TERMINAL_STATUSES, BotRunRecord
from secbaas.community.logger import get_logger

from ._event_store import A2aEvent, A2aEventStore

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.repository.bot_run_queue import (
        BotRunQueueRepository,
    )

_DEFAULT_TIMEOUT_SECONDS = 660.0
_MAX_POLL_INTERVAL_SECONDS = 1.0

logger = get_logger("core-a2a")


class A2aTaskEngine:
    """Query and cancel A2A runs using the existing BaaS run and queue tables."""

    def __init__(
        self,
        run_repository: BotRunRepository,
        queue_repository: BotRunQueueRepository,
        event_store: A2aEventStore,
    ) -> None:
        self._run_repository = run_repository
        self._queue_repository = queue_repository
        self._event_store = event_store

    def get(self, task_id: str) -> dict[str, object]:
        run = self._run_repository.get_by_run_id(task_id)
        if run is None:
            raise KeyError(task_id)
        return {
            "task_id": task_id,
            "run_id": run.run_id,
            "bot_id": run.bot_id,
            "status": run.status,
            "completed_at": run.completed_at,
        }

    def get_events(
        self,
        run_id: str,
        *,
        last_seq: int = 0,
        limit: int = 100,
    ) -> list[A2aEvent]:
        return self._event_store.read(
            run_id,
            last_seq=last_seq,
            limit=limit,
        )

    def get_watermark(self, run_id: str) -> str | None:
        """Latest persisted frame signal for cheap poll gating."""
        return self._event_store.watermark(run_id)

    async def wait_result(
        self,
        task_id: str,
        *,
        timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
        poll_interval: float = 0.1,
    ) -> A2aTaskResult:
        """Wait for a terminal result with a bounded, backed-off DB poll."""

        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        if poll_interval <= 0:
            raise ValueError("poll_interval must be greater than zero")

        deadline = time.monotonic() + timeout_seconds
        delay = poll_interval
        while True:
            run = await asyncio.to_thread(
                self._run_repository.get_by_run_id,
                task_id,
            )
            result = _result(run, task_id)
            if result is not None:
                return result

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "a2a task wait timed out run_id=%s timeout_s=%g",
                    task_id,
                    timeout_seconds,
                )
                return await self._timeout_result(task_id, timeout_seconds)

            await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, _MAX_POLL_INTERVAL_SECONDS)

    async def _timeout_result(
        self,
        task_id: str,
        timeout_seconds: float,
    ) -> A2aTaskResult:
        """Close a nonterminal wait without leaving the request attached."""
        run = await asyncio.to_thread(
            self._run_repository.get_by_run_id,
            task_id,
        )
        result = _result(run, task_id)
        if result is not None:
            return result

        error = f"A2A task wait timed out after {timeout_seconds:g}s"
        await asyncio.to_thread(
            self._run_repository.update_timeout,
            task_id,
            error,
        )
        run = await asyncio.to_thread(
            self._run_repository.get_by_run_id,
            task_id,
        )
        result = _result(run, task_id)
        self._event_store.append(
            task_id,
            chunk_type="A2A_TERM",
            payload={
                "task_id": task_id,
                "run_id": task_id,
                "state": result.status if result is not None else "TIME_OUT",
                "reason": result.error or error,
                **({"text": result.text} if result is not None and result.text else {}),
            },
        )
        if result is not None:
            return result
        return A2aTaskResult(
            task_id=task_id,
            status="TIME_OUT",
            error=error,
        )

    def cancel(self, task_id: str) -> bool:
        run = self._run_repository.get_by_run_id(task_id)
        if run is None:
            logger.info("a2a cancel skipped run_id=%s reason=run_not_found", task_id)
            return False
        if run.status in TERMINAL_STATUSES:
            logger.info(
                "a2a cancel skipped run_id=%s reason=already_terminal status=%s",
                task_id,
                run.status,
            )
            return False
        self._run_repository.update_aborted(
            task_id,
            "canceled by A2A CancelTask",
        )
        self._queue_repository.request_abort(task_id)
        self._event_store.append(
            task_id,
            chunk_type="A2A_TERM",
            payload={
                "task_id": task_id,
                "run_id": task_id,
                "state": "CANCELED",
                "reason": "canceled by A2A CancelTask",
            },
        )
        logger.info(
            "a2a run canceled run_id=%s previous_status=%s", task_id, run.status
        )
        return True


def _result(
    run: BotRunRecord | None,
    task_id: str,
) -> A2aTaskResult | None:
    if run is None:
        raise KeyError(task_id)
    if run.status not in TERMINAL_STATUSES:
        return None
    return A2aTaskResult(
        task_id=task_id,
        status=run.status,
        text=run.result_content_long or run.result_content or "",
        error=run.error,
    )
