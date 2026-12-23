"""Shared database-backed distributed scan lock + lease renewal for dormant-bot scans."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import TypeVar

from agentclaw.community.core.repository.protocols.bot import (
    BotRestartLockRepositoryProtocol,
)
from agentclaw.community.log import get_logger


logger = get_logger()

SCAN_LOCK_ENTITY_ID = "__system__"
SCAN_LOCK_BOT_ID = "dormant_scan"
SCAN_LOCK_TTL = 1800  # 30 min — lease TTL renewed periodically during long scans
SCAN_LOCK_RENEW_INTERVAL = 300  # 5 min — renew lease via BotRestartLockRepositoryProtocol.renew

_T = TypeVar("_T")

_ACTIVE_SCAN_LEASE_LOST: ContextVar[asyncio.Event | None] = ContextVar(
    "_ACTIVE_SCAN_LEASE_LOST", default=None
)


class ScanLeaseLostError(RuntimeError):
    """Raised when a running dormant scan loses its distributed lock lease."""


def assert_scan_lease_held() -> None:
    """Abort the active scan immediately if its distributed lock lease was lost."""
    lease_lost = _ACTIVE_SCAN_LEASE_LOST.get()
    if lease_lost is not None and lease_lost.is_set():
        raise ScanLeaseLostError("Dormant scan lock lease lost; aborting scan")


def acquire_dormant_scan_lock(
    locks: BotRestartLockRepositoryProtocol,
    env: str,
    holder: str,
) -> str | None:
    """Acquire the shared database-backed dormant scan lock for ``env``.

    If an existing lock row is stale (``gmt_modified`` older than ``SCAN_LOCK_TTL``
    on the database clock), performs a token-fenced release and retries once so a
    crashed worker's lock can be safely reclaimed. Returns the fencing token on
    success, or ``None`` if another active scan holds the lock.
    """
    record = locks.acquire(env, SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, holder)
    if record is None:
        stale = locks.get_if_stale(
            env,
            SCAN_LOCK_ENTITY_ID,
            SCAN_LOCK_BOT_ID,
            SCAN_LOCK_TTL,
            use_modified=True,
        )
        if stale is not None:
            reclaimed = locks.release_if_stale(
                env,
                SCAN_LOCK_ENTITY_ID,
                SCAN_LOCK_BOT_ID,
                stale.lock_token,
                SCAN_LOCK_TTL,
                use_modified=True,
            )
            if reclaimed:
                logger.warning(
                    "[dormant] reclaimed stale scan lock env=%s holder=%s token=%s",
                    env,
                    stale.holder_user_id,
                    stale.lock_token,
                )
                record = locks.acquire(
                    env, SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, holder
                )
    return record.lock_token if record is not None else None


def release_dormant_scan_lock(
    locks: BotRestartLockRepositoryProtocol,
    env: str,
    lock_token: str,
) -> bool:
    """Release the shared database-backed dormant scan lock using its fencing token."""
    return locks.release(
        env, SCAN_LOCK_ENTITY_ID, SCAN_LOCK_BOT_ID, lock_token
    )


async def _renew_scan_lock_loop(
    locks: BotRestartLockRepositoryProtocol,
    env: str,
    token: str,
    scan_done: asyncio.Event,
    lease_lost: asyncio.Event,
    scan_task: asyncio.Task[_T],
) -> None:
    """Periodically renew the scan lock while a scan is running.

    On renewal rejection or error, marks ``lease_lost`` and cancels ``scan_task``
    so the scan stops performing lifecycle side effects once lock ownership is no
    longer guaranteed.
    """
    executor = ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="dormant-scan-lease"
    )
    try:
        while not scan_done.is_set():
            try:
                await asyncio.wait_for(
                    scan_done.wait(), timeout=SCAN_LOCK_RENEW_INTERVAL
                )
                return
            except TimeoutError:
                pass

            try:
                async with asyncio.timeout(SCAN_LOCK_RENEW_INTERVAL):
                    renewed = await asyncio.get_running_loop().run_in_executor(
                        executor,
                        copy_context().run,
                        locks.renew,
                        env,
                        SCAN_LOCK_ENTITY_ID,
                        SCAN_LOCK_BOT_ID,
                        token,
                    )
            except Exception as exc:
                logger.warning(
                    "[dormant] scan lease renewal failed env=%s error=%s — stopping scan",
                    env,
                    type(exc).__name__,
                )
                lease_lost.set()
                scan_task.cancel()
                return
            if not renewed:
                logger.warning(
                    "[dormant] lost scan lease env=%s — stopping scan", env
                )
                lease_lost.set()
                scan_task.cancel()
                return
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


async def run_with_scan_lock_renewal(
    locks: BotRestartLockRepositoryProtocol,
    env: str,
    token: str,
    coro_factory: Callable[[], Awaitable[_T]],
) -> _T:
    """Run a scan coroutine while renewing the acquired lock, then release it.

    Raises :class:`ScanLeaseLostError` and stops the scan if lease renewal fails
    or returns ``False``.
    """
    scan_done = asyncio.Event()
    lease_lost = asyncio.Event()
    ctx_token = _ACTIVE_SCAN_LEASE_LOST.set(lease_lost)
    scan_task: asyncio.Task[_T] = asyncio.create_task(coro_factory())
    renew_task = asyncio.create_task(
        _renew_scan_lock_loop(
            locks, env, token, scan_done, lease_lost, scan_task
        )
    )
    try:
        try:
            result = await scan_task
        except asyncio.CancelledError:
            if lease_lost.is_set():
                raise ScanLeaseLostError(
                    f"Lost dormant scan lock lease for env={env}"
                ) from None
            raise
        if lease_lost.is_set():
            raise ScanLeaseLostError(
                f"Lost dormant scan lock lease for env={env}"
            )
        return result
    finally:
        scan_done.set()
        _ACTIVE_SCAN_LEASE_LOST.reset(ctx_token)
        try:
            if not renew_task.done():
                renew_task.cancel()
            try:
                await renew_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("[dormant] scan lease renewal task ended with error")
        finally:
            try:
                release_dormant_scan_lock(locks, env, token)
            except Exception as exc:
                logger.warning(
                    "[dormant] release_dormant_scan_lock failed env=%s error=%s",
                    env,
                    exc,
                )
