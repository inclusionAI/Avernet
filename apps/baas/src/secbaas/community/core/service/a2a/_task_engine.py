from __future__ import annotations

from typing import TYPE_CHECKING

from secbaas.community.core.repository.bot_run import TERMINAL_STATUSES

from ._event_store import A2aEvent, A2aEventStore

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.repository.bot_run_queue import (
        BotRunQueueRepository,
    )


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

    def get(self, run_id: str) -> dict[str, object]:
        run = self._run_repository.get_by_run_id(run_id)
        if run is None:
            raise KeyError(run_id)
        return {
            "task_id": run.run_id,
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

    def cancel(self, run_id: str) -> bool:
        run = self._run_repository.get_by_run_id(run_id)
        if run is None:
            return False
        if run.status in TERMINAL_STATUSES:
            return False
        self._run_repository.update_aborted(
            run_id,
            "canceled by A2A CancelTask",
        )
        self._queue_repository.request_abort(run_id)
        self._event_store.append(
            run_id,
            chunk_type="A2A_TERM",
            payload={
                "task_id": run_id,
                "state": "CANCELED",
                "reason": "canceled by A2A CancelTask",
            },
        )
        return True
