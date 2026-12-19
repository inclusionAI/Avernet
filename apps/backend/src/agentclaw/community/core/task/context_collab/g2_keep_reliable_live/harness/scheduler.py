"""Lifecycle-managed minute tick in the bootstrap's trusted data scope."""

import asyncio

from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from .service import ColletHarness
from ...collaboration import CollaborationSchedulerReadiness

logger = get_logger()


class ColletHarnessScheduler(LifecycleBase):
    """SQL action reservations coordinate replicas; no process-local dedup."""

    def __init__(
        self,
        harness: ColletHarness,
        readiness: CollaborationSchedulerReadiness | None = None,
    ) -> None:
        self._harness = harness
        self._readiness = readiness
        self._task: asyncio.Task | None = None

    async def startup(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name="context-collab-harness"
            )

        if self._readiness is not None:
            self._readiness.running = self._task is not None and not self._task.done()

    async def shutdown(self) -> None:
        if self._readiness is not None:
            self._readiness.running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                result = await self._harness.run_once()
                logger.info("CONTEXT_COLLAB harness.tick result=%s", result)
            except Exception as exc:  # noqa: BLE001 - one bad scan must not stop supervision
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.tick_failed error_type=%s",
                    type(exc).__name__,
                )
