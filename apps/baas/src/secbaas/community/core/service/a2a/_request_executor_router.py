from __future__ import annotations

from typing import Protocol

from secbaas.community.core.repository.bot_run_queue import BotRunQueueRecord
from secbaas.community.logger import get_logger

logger = get_logger("core-a2a")


class Executor(Protocol):
    async def execute(self, record: BotRunQueueRecord) -> None: ...


class RequestExecutorRouter:
    """Route queue work items to the legacy message executor or A2A executor."""

    def __init__(
        self,
        message_executor: Executor,
        a2a_executor: Executor,
    ) -> None:
        self._message_executor = message_executor
        self._a2a_executor = a2a_executor

    async def execute(self, record: BotRunQueueRecord) -> None:
        request_type = record.meta.get("request_type", "message")
        if request_type == "a2a_task":
            logger.debug(
                "a2a queue item routed run_id=%s tenant=%s executor=a2a",
                record.run_id,
                record.bot_id,
            )
            await self._a2a_executor.execute(record)
            return
        await self._message_executor.execute(record)
