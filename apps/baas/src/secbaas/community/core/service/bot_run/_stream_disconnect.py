"""Keep the active session reserved through an inline stream cancellation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from weakref import ReferenceType, ref

from anyio import CancelScope

from secbaas.community.api.sse import StreamChunk
from secbaas.community.logger import get_logger

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.service.distributed_lock import DistributedLockService

logger = get_logger("core-bot-run")

# Only direct streams opt in. Queue workers own their own cancellation protocol.
# Pooled transport tasks can inherit the context and outlive the request.
_current_stream: ContextVar[ReferenceType[DirectStream] | None] = ContextVar(
    "direct_stream", default=None
)


async def disconnect_current_stream() -> None:
    current = _current_stream.get()
    stream = current() if current else None
    if stream is not None and not stream.terminal:
        await stream.disconnect()


class DirectStream:
    """Bind cancellation to the current read, never across a yield to the caller."""

    def __init__(
        self, stream: AsyncIterator[StreamChunk], cleanup: Callable[[], Awaitable[None]]
    ) -> None:
        self._stream = stream
        self._cleanup = cleanup
        self.terminal = False
        self.started = False
        self.handled = False

    def __aiter__(self) -> DirectStream:
        return self

    async def __anext__(self) -> StreamChunk:
        token = _current_stream.set(ref(self))
        try:
            chunk = await anext(self._stream)
            self.started = True
            self.terminal = chunk.type in {"final", "error", "rate_limit", "aborted"}
            return chunk
        finally:
            _current_stream.reset(token)

    async def disconnect(self) -> None:
        self.handled = True
        await finish_disconnect(self._cleanup)


@asynccontextmanager
async def _abort_guard(
    locks: DistributedLockService | None, run_id: str
) -> AsyncIterator[bool]:
    if locks is None:
        yield True
        return
    # A concurrent explicit abort holds this lock across its session-scoped RPC.
    # Never block the event loop that must finish that RPC and release the lock.
    deadline = asyncio.get_running_loop().time() + 60
    while True:
        with locks.try_lock(
            lock_name=f"bot-run-abort:{run_id}", expire_seconds=30
        ) as lock:
            if lock.acquired:
                yield True
                return
        if asyncio.get_running_loop().time() >= deadline:
            yield False
            return
        await asyncio.sleep(0.1)


async def abort_stream(
    repo: BotRunRepository,
    locks: DistributedLockService | None,
    run_id: str,
    notify: Callable[[], Awaitable[None]],
) -> None:
    """Serialize with explicit run aborts. Publish terminal only after notification."""
    async with _abort_guard(locks, run_id) as acquired:
        if not acquired:
            repo.update_error(run_id=run_id, error="stream abort lock timeout")
            logger.info(
                "[stream_disconnect.abort_stream] run_id=%s abort_sent=False "
                "reason=lock_timeout",
                run_id,
            )
            return
        run = repo.get_by_run_id(run_id)
        if run is None or run.status != "RUNNING":
            logger.info(
                "[stream_disconnect.abort_stream] run_id=%s abort_sent=False "
                "reason=not_running status=%s",
                run_id,
                run.status if run is not None else None,
            )
            return
        abort_sent = False
        try:
            async with asyncio.timeout(60):
                await notify()
            abort_sent = True
        except (Exception, asyncio.CancelledError):
            logger.warning("stream abort failed run_id=%s", run_id, exc_info=True)
        repo.update_aborted(run_id, "stream interrupted")
        repo.mark_abort_dispatched(run_id)
        logger.info(
            "[stream_disconnect.abort_stream] run_id=%s abort_sent=%s",
            run_id,
            abort_sent,
        )


async def finish_disconnect(cleanup: Callable[[], Awaitable[None]]) -> None:
    """Join cleanup even under ASGI level cancellation or repeated task.cancel()."""
    with CancelScope(shield=True):
        task = asyncio.ensure_future(cleanup())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        task.result()
        if cancelled:
            raise asyncio.CancelledError
