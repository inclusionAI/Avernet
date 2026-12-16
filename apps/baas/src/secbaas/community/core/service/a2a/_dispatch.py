from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from secbaas.community.api.a2a import A2aGatewayRequest, A2aRunReceipt

from ._event_store import A2aEventStore

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.repository.bot_run_queue import (
        BotRunQueueRepository,
    )


class A2aRunDispatcher:
    """Create the BaaS run and queue work item for an A2A task."""

    def __init__(
        self,
        run_repository: BotRunRepository,
        queue_repository: BotRunQueueRepository,
        event_store: A2aEventStore,
    ) -> None:
        self._run_repository = run_repository
        self._queue_repository = queue_repository
        self._event_store = event_store

    async def dispatch(self, request: A2aGatewayRequest) -> A2aRunReceipt:
        # The database primary key is BaaS-owned.  A client-supplied task ID is
        # correlation metadata only, so a hostile or duplicated upstream ID can
        # never occupy the bot_run primary key.
        run_id = uuid.uuid4().hex
        request_metadata = request.metadata or {}
        external_task_id = request.task_id or request_metadata.get("external_task_id")
        if not isinstance(external_task_id, str):
            external_task_id = None
        metadata = {
            **request_metadata,
            "request_type": "a2a_task",
            "task_id": run_id,
            "context_id": request.context_id,
            "tenant": request.tenant,
            "message": request.message,
        }
        if external_task_id:
            metadata["external_task_id"] = external_task_id

        self._run_repository.insert_run(
            run_id=run_id,
            bot_id=request.tenant,
            api_key_prefix=str(request_metadata.get("api_key_prefix", "A2A")),
            message_long=request.message,
            metadata=metadata,
            external_task_id=external_task_id,
        )
        self._queue_repository.insert_queue(
            run_id=run_id,
            bot_id=request.tenant,
            session_id=request.context_id or None,
            meta=metadata,
        )

        self._event_store.append(
            run_id,
            chunk_type="A2A_TASK",
            payload={
                **metadata,
                "state": "SUBMITTED",
            },
        )

        return A2aRunReceipt(
            run_id=run_id,
            task_id=external_task_id or run_id,
            context_id=request.context_id,
            bot_id=request.tenant,
        )
