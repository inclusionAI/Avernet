from __future__ import annotations

import time

from secbaas.community.api.a2a import A2aGatewayRequest, A2aGatewayResult
from secbaas.community.core.repository.bot_run import BotRunRepository
from secbaas.community.core.repository.bot_run_queue import BotRunQueueRecord
from secbaas.community.logger import get_logger

from ._event_store import A2aEventStore
from ._gateway_service import A2aGatewayService

logger = get_logger("core-a2a")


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
            logger.warning(
                "a2a run skipped run_id=%s tenant=%s reason=run_not_found",
                record.run_id,
                record.bot_id,
            )
            return

        request = A2aGatewayRequest(
            tenant=record.bot_id,
            task_id=record.run_id,
            context_id=record.session_id or "",
            message=run.message_long or "",
            metadata=run.metadata or {},
        )

        logger.info(
            "a2a run executing run_id=%s tenant=%s context_id=%s msg_len=%d",
            record.run_id,
            request.tenant,
            request.context_id,
            len(request.message),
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
        started = time.monotonic()
        try:
            result: A2aGatewayResult = await self._gateway_service.execute(request)
        except Exception:
            logger.exception(
                "a2a run failed run_id=%s tenant=%s context_id=%s cost_ms=%d",
                record.run_id,
                request.tenant,
                request.context_id,
                _cost_ms(started),
            )
            raise

        logger.info(
            "a2a run succeeded run_id=%s tenant=%s context_id=%s text_len=%d "
            "cost_ms=%d",
            record.run_id,
            request.tenant,
            request.context_id,
            len(result.text),
            _cost_ms(started),
        )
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


def _cost_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
