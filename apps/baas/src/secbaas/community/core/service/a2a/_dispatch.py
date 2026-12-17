from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from secbaas.community.api.a2a import A2aGatewayRequest, A2aRunReceipt
from secbaas.community.logger import get_logger
from secbaas.community.tracer import get_tracer_plugin

from ._event_store import A2aEventStore

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.repository.bot_run_queue import (
        BotRunQueueRepository,
    )

logger = get_logger("core-a2a")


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
        run_id = request.task_id or uuid.uuid4().hex
        request_metadata = request.metadata or {}
        metadata = {
            **request_metadata,
            "request_type": "a2a_task",
            "task_id": run_id,
            "context_id": request.context_id,
            "tenant": request.tenant,
            "message": request.message,
        }
        metadata.pop("external_task_id", None)

        self._run_repository.insert_run(
            run_id=run_id,
            bot_id=request.tenant,
            api_key_prefix=str(request_metadata.get("api_key_prefix", "A2A")),
            message_long=request.message,
            metadata=metadata,
        )
        # 入站请求的 trace context 随队列工作项下传，Worker 侧
        # `_trace_context_from_meta` 据此把执行 span 挂回同一 trace。
        # 只写入队列 meta，不污染 run metadata 与 A2A_TASK 事件载荷。
        queue_meta = dict(metadata)
        trace_carrier: dict[str, str] = {}
        get_tracer_plugin().inject_context(trace_carrier)
        if trace_carrier:
            queue_meta["traceparent"] = trace_carrier
        self._queue_repository.insert_queue(
            run_id=run_id,
            bot_id=request.tenant,
            session_id=request.context_id or None,
            meta=queue_meta,
        )

        self._event_store.append(
            run_id,
            chunk_type="A2A_TASK",
            payload={
                **metadata,
                "state": "SUBMITTED",
            },
        )

        logger.info(
            "a2a run dispatched run_id=%s tenant=%s context_id=%s msg_len=%d",
            run_id,
            request.tenant,
            request.context_id,
            len(request.message),
        )
        return A2aRunReceipt(
            run_id=run_id,
            task_id=run_id,
            context_id=request.context_id,
            bot_id=request.tenant,
        )
