from __future__ import annotations

import time

from secbaas.community.api.a2a import A2aGatewayRequest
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
        self._append(record, "A2A_STATUS", {"state": "WORKING"})
        started = time.monotonic()
        parts: list[str] = []
        metadata: dict[str, object] = {}
        try:
            async for chunk in self._gateway_service.stream(request):
                metadata.update(chunk.metadata)
                if chunk.text:
                    parts.append(chunk.text)
                    self._append(record, "A2A_DELTA", {"text": chunk.text})
        except Exception:
            logger.exception(
                "a2a run failed run_id=%s tenant=%s context_id=%s cost_ms=%d",
                record.run_id,
                request.tenant,
                request.context_id,
                _cost_ms(started),
            )
            self._append(
                record,
                "A2A_TERM",
                {"state": "FAILED", "reason": "downstream a2a task failed"},
            )
            raise

        text = "".join(parts)
        logger.info(
            "a2a run succeeded run_id=%s tenant=%s context_id=%s text_len=%d "
            "cost_ms=%d",
            record.run_id,
            request.tenant,
            request.context_id,
            len(text),
            _cost_ms(started),
        )
        self._run_repository.update_result(
            run_id=record.run_id,
            content_long=text,
            extra={
                **metadata,
                "request_type": "a2a_task",
                "session_id": record.session_id,
            },
        )
        self._append(
            record,
            "A2A_TERM",
            {
                **metadata,
                "state": "COMPLETED",
                "reason": "downstream a2a task completed",
                "text": text,
            },
        )

    def _append(
        self,
        record: BotRunQueueRecord,
        chunk_type: str,
        payload: dict[str, object],
    ) -> None:
        self._event_store.append(
            record.run_id,
            chunk_type=chunk_type,
            payload={
                "task_id": record.run_id,
                "context_id": record.session_id,
                "tenant": record.bot_id,
                **payload,
            },
        )


def _cost_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
