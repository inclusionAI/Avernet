from __future__ import annotations

from secbaas.community.api.a2a import A2aGatewayRequest, A2aGatewayResult
from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRecord

from ._event_store import A2aEventStore
from ._gateway_service import A2aGatewayService


class A2aRunExecutor:
    """Execute an A2A queue work item through the A2A gateway service."""

    def __init__(
        self,
        run_repository: BotRunRepository,
        gateway_service: A2aGatewayService,
        event_store: A2aEventStore,
    ) -> None:
        self._run_repository = run_repository
        self._gateway_service = gateway_service
        self._event_store = event_store

    async def execute(self, record: BotRunQueueRecord) -> None:
        run = self._run_repository.get_by_run_id(record.run_id)
        if run is None:
            return

        request = A2aGatewayRequest(
            tenant=record.bot_id,
            task_id=getattr(run, "external_task_id", None) or record.run_id,
            context_id=record.session_id or "",
            message=run.message_long or "",
            metadata=run.metadata or {},
        )

        self._event_store.append(
            record.run_id,
            chunk_type="A2A_STATUS",
            payload={
                "state": "WORKING",
                "task_id": record.run_id,
                "context_id": record.session_id,
                "tenant": request.tenant,
            },
        )
        result: A2aGatewayResult = await self._gateway_service.execute(request)

        self._run_repository.update_result(
            run_id=record.run_id,
            content_long=result.text,
            extra={
                **(result.metadata or {}),
                "request_type": "a2a_task",
                "session_id": record.session_id,
            },
        )

        self._event_store.append(
            record.run_id,
            chunk_type="A2A_TERM",
            payload={
                **(result.metadata or {}),
                "state": "COMPLETED",
                "reason": "downstream a2a task completed",
                "task_id": record.run_id,
                "context_id": record.session_id,
                "tenant": request.tenant,
                "text": result.text,
            },
        )
