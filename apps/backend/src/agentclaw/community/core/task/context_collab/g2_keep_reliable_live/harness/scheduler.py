"""Lifecycle-managed minute tick in the bootstrap's trusted data scope.

The tick only scans and enqueues: remote history reads, claims and sends are
owned by the harness worker pool, so one slow request can no longer delay the
next minute's scan or the other candidates. Shutdown withdraws readiness first,
then stops reception and lets the harness drain its in-flight work in bounds.
"""

import asyncio

from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger

from ...collaboration import CollaborationSchedulerReadiness
from .service import ColletHarness

logger = get_logger()


class ColletHarnessScheduler(LifecycleBase):
    """SQL action reservations coordinate replicas; the queue only bounds one process."""

    def __init__(
        self,
        harness: ColletHarness,
        readiness: CollaborationSchedulerReadiness | None = None,
        *,
        tick_seconds: float = 60.0,
    ) -> None:
        self._harness = harness
        self._readiness = readiness
        self._tick_seconds = tick_seconds
        self._task: asyncio.Task | None = None

    async def startup(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(
                self._loop(), name="context-collab-harness"
            )

        if self._readiness is not None:
            self._readiness.running = self._task is not None and not self._task.done()

    async def shutdown(self) -> None:
        # Readiness goes down before the loop stops accepting or the pool drains,
        # so Host admission never observes a half-closed scheduler as ready.
        if self._readiness is not None:
            self._readiness.running = False
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        close = getattr(self._harness, "shutdown", None)
        if close is not None:
            await close()

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._tick_seconds)
            try:
                result = await self._harness.scan_once()
                logger.info("CONTEXT_COLLAB harness.tick result=%s", result)
            except Exception as exc:  # noqa: BLE001 - one bad scan must not stop supervision
                logger.warning(
                    "CONTEXT_COLLAB_ERROR, harness.tick_failed error_type=%s",
                    type(exc).__name__,
                )
