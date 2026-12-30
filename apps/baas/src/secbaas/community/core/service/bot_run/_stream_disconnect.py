"""Keep the active session reserved through an inline stream cancellation."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from weakref import ReferenceType, ref

from anyio import CancelScope

from secbaas.community.api.sse import StreamChunk
from secbaas.community.core.service.config import SystemConfigKey
from secbaas.community.logger import get_logger

if TYPE_CHECKING:
    from secbaas.community.api.config_manage import SystemConfigManageService
    from secbaas.community.core.repository.bot_run import BotRunRepository
    from secbaas.community.core.service.distributed_lock import DistributedLockService

logger = get_logger("core-bot-run")

# Same cadence as TaskMessageDispatcher._watch_abort; the run row is the
# cross-instance abort signal for direct streams, which are not tracked tasks.
ABORT_POLL_SECONDS = 1.0


def _run_aborted(repo: BotRunRepository, run_id: str) -> bool:
    try:
        run = repo.get_by_run_id(run_id)
    except Exception:
        logger.warning("abort poll failed run_id=%s", run_id, exc_info=True)
        return False
    return run is not None and run.status == "ABORTED"


async def aclose_stream(stream: AsyncIterator[StreamChunk]) -> None:
    """Close the engine stream without re-running the abort handshake."""
    aclose = getattr(stream, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except Exception:
        logger.warning("closing aborted engine stream failed", exc_info=True)


async def iter_with_abort_poll(
    source: AsyncIterator[StreamChunk], repo: BotRunRepository, run_id: str
) -> AsyncIterator[StreamChunk]:
    """Yields chunks from ``source`` while polling the run row at a fixed
    wall-clock cadence. Each read runs in its own task so a silent engine
    (long thinking, tool call, or an engine ignoring ``chat.abort``) cannot
    starve the poll; a busy engine does not either, because the check is
    driven by time rather than by read timeouts. On ``ABORTED`` the in-flight
    read is cancelled, any chunk it already produced is dropped, the engine
    stream is closed and a single ``aborted`` terminal chunk ends the stream,
    mirroring engine-reported aborts.
    """
    loop = asyncio.get_running_loop()
    next_check = loop.time() + ABORT_POLL_SECONDS
    pending: asyncio.Task[StreamChunk] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(source.__anext__())
            done, _ = await asyncio.wait(
                {pending}, timeout=max(0.0, next_check - loop.time())
            )
            now = loop.time()
            if now >= next_check:
                next_check = now + ABORT_POLL_SECONDS
                if _run_aborted(repo, run_id):
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                    await aclose_stream(source)
                    logger.info(
                        "[stream_disconnect] run aborted while streaming, closed "
                        "engine stream run_id=%s",
                        run_id,
                    )
                    yield StreamChunk(type="aborted", content="run aborted")
                    return
            if not done:
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            pending = None
            yield chunk
    finally:
        # Consumer cancelled or disconnected: never leak an in-flight read, and
        # let the engine stream's own cancellation cleanup settle the run first
        # so the dispatcher's disconnect path does not notify the engine twice.
        if pending is not None and not pending.done():
            pending.cancel()
            with CancelScope(shield=True):
                await asyncio.gather(pending, return_exceptions=True)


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


def should_abort_on_disconnect(
    system_config_service: SystemConfigManageService | None,
    engine_type: str | None,
) -> bool:
    """Resolve per-engine direct-SSE disconnect auto-abort switch from system_config.

    Lookup order:
    ``bot_run.stream_disconnect_abort_enabled.{engine_type}`` -> ``.default``.
    Defaults to True when unconfigured, invalid, or on read failure.
    """
    if system_config_service is None:
        return True
    keys: list[str] = []
    normalized = (engine_type or "").strip()
    if normalized:
        keys.append(f"{SystemConfigKey.STREAM_DISCONNECT_ABORT_ENABLED}.{normalized}")
    keys.append(f"{SystemConfigKey.STREAM_DISCONNECT_ABORT_ENABLED}.default")
    for key in keys:
        try:
            config = system_config_service.get_config(key)
        except Exception:
            logger.warning(
                "[stream_disconnect] failed to read disconnect abort config "
                "key=%s, falling back",
                key,
                exc_info=True,
            )
            continue
        if config is None:
            continue
        val = (config.conf_value or "").strip().lower()
        if val == "true":
            return True
        if val == "false":
            return False
        if val:
            logger.warning(
                "[stream_disconnect] invalid disconnect abort config "
                "key=%s value=%r, ignoring",
                key,
                config.conf_value,
            )
    return True


def log_stream_cancelled(
    *,
    run_id: str,
    session_id: str,
    exc: BaseException,
    direct: DirectStream | None,
    chunk_count: int,
    tracker_terminal: bool,
    abort_on_disconnect: bool,
) -> None:
    started = direct.started if direct is not None else chunk_count > 0
    terminal = direct.terminal if direct is not None else tracker_terminal
    handled = direct.handled if direct is not None else False
    logger.info(
        "[TaskMessageDispatcher.dispatch_send_stream] stream cancelled: "
        "run_id=%s session_id=%s reason=%s started=%s terminal=%s "
        "handled=%s chunks=%d abort_enabled=%s",
        run_id,
        session_id,
        type(exc).__name__,
        started,
        terminal,
        handled,
        chunk_count,
        abort_on_disconnect,
    )


async def until_aborted(
    stream: AsyncIterator[StreamChunk], signal: asyncio.Future[None]
) -> AsyncGenerator[StreamChunk, None]:
    """Stop a blocked engine read, never the consumer paused at a yield."""
    try:
        while not signal.done():
            read = asyncio.ensure_future(anext(stream, None))
            try:
                await asyncio.wait((read, signal), return_when=asyncio.FIRST_COMPLETED)
                if signal.done():
                    break
                chunk = read.result()
            finally:
                if not read.done():
                    read.cancel()
                    await asyncio.gather(read, return_exceptions=True)
                elif not read.cancelled():
                    read.exception()
            if chunk is None:
                return
            yield chunk
    finally:
        signal.cancel()
        if hasattr(stream, "aclose"):
            await stream.aclose()
    yield StreamChunk(type="aborted", content="aborted")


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

    async def aclose(self) -> None:
        """Close the engine stream without re-running the abort handshake."""
        aclose = getattr(self._stream, "aclose", None)
        if aclose is not None:
            await aclose()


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


def _log_if_not_running(repo: BotRunRepository, run_id: str) -> bool:
    run = repo.get_by_run_id(run_id)
    if run is not None and run.status == "RUNNING":
        return False
    logger.info(
        "[stream_disconnect.abort_stream] run_id=%s abort_sent=False "
        "reason=not_running status=%s",
        run_id,
        run.status if run is not None else None,
    )
    return True


async def abort_stream(
    repo: BotRunRepository,
    locks: DistributedLockService | None,
    run_id: str,
    notify: Callable[[], Awaitable[None]],
) -> None:
    """Serialize with explicit run aborts. Publish terminal only after notification.

    A run that already left RUNNING has nothing left to publish; returning
    before the lock avoids waiting behind an in-flight explicit abort whose
    engine RPC may be slow.
    """
    if _log_if_not_running(repo, run_id):
        return
    async with _abort_guard(locks, run_id) as acquired:
        if not acquired:
            repo.update_error(run_id=run_id, error="stream abort lock timeout")
            logger.info(
                "[stream_disconnect.abort_stream] run_id=%s abort_sent=False "
                "reason=lock_timeout",
                run_id,
            )
            return
        if _log_if_not_running(repo, run_id):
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
