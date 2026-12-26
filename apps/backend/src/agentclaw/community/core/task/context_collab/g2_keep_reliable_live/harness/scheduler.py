"""Lifecycle-managed minute scan plus a fixed worker pool.

The loop only scans and enqueues. Worker tasks own every history read, SQL
claim and external send, so a slow provider call cannot delay the next tick.
Shutdown is ordered: withdraw readiness, stop accepting, drain within a
deadline, then cancel whatever is still running.
"""

import asyncio

from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from .service import ColletHarness
from ...collaboration import CollaborationSchedulerReadiness

logger = get_logger()


class ColletHarnessScheduler(LifecycleBase):
    """SQL action reservations coordinate replicas; process-local dedup is bounded."""

    def __init__(
        self,
        harness: ColletHarness,
        readiness: CollaborationSchedulerReadiness | None = None,
        *,
        drain_timeout: float | None = None,
    ) -> None:
        self._harness = harness
        self._readiness = readiness
        self._drain_timeout = drain_timeout
        self._task: asyncio.Task | None = None

    async def startup(self) -> None:
        if self._task is None:
            await self._harness.start(persistent=True)
            self._task = asyncio.create_task(
                self._loop(), name="context-collab-harness"
            )

        if self._readiness is not None:
            self._readiness.running = (
                self._task is not None
                and not self._task.done()
                and self._harness.running
            )

    async def shutdown(self) -> None:
        if self._readiness is not None:
            self._readiness.running = False
        # Stop the producer first so no new candidate is admitted while the
        # pool drains. The tick task is cancelled before the bounded drain.
        self._harness.stop_accepting()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await self._harness.drain(self._drain_timeout)
        await self._harness.aclose()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                result = await self._harness.scan_once()
                logger.info("CONTEXT_COLLAB harness.tick result=%s", result)
            except Exception as exc:  # noqa: BLE001 - one bad scan must not stop supervision
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.tick_failed error_type=%s",
                    type(exc).__name__,
                )
