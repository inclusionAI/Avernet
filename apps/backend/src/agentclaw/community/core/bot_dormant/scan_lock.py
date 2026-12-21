"""Shared distributed scan lock + lease renewal for dormant-bot scans."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar, copy_context
from typing import TypeVar

from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin


logger = get_logger()

SCAN_LOCK_KEY_PREFIX = "bot_dormant_scan_lock"
SCAN_LOCK_TTL = 1800  # 30 min — lease TTL renewed periodically during long scans
SCAN_LOCK_RENEW_INTERVAL = 300  # 5 min — renew lease via CachePlugin.renew_lock_strict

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


def scan_lock_key(env: str) -> str:
    """Return the shared distributed scan lock key for an environment."""
    return f"{SCAN_LOCK_KEY_PREFIX}:{env}"


async def _renew_scan_lock_loop(
    cache: CachePlugin,
    lock_key: str,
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
                        cache.renew_lock_strict,
                        lock_key,
                        token,
                        SCAN_LOCK_TTL,
                    )
            except Exception as exc:
                logger.warning(
                    "[dormant] scan lease renewal failed lock=%s error=%s — stopping scan",
                    lock_key,
                    type(exc).__name__,
                )
                lease_lost.set()
                scan_task.cancel()
                return
            if not renewed:
                logger.warning(
                    "[dormant] lost scan lease lock=%s — stopping scan", lock_key
                )
                lease_lost.set()
                scan_task.cancel()
                return
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


async def run_with_scan_lock_renewal(
    cache: CachePlugin,
    lock_key: str,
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
            cache, lock_key, token, scan_done, lease_lost, scan_task
        )
    )
    try:
        try:
            result = await scan_task
        except asyncio.CancelledError:
            if lease_lost.is_set():
                raise ScanLeaseLostError(
                    f"Lost dormant scan lock lease for {lock_key}"
                ) from None
            raise
        if lease_lost.is_set():
            raise ScanLeaseLostError(
                f"Lost dormant scan lock lease for {lock_key}"
            )
        return result
    finally:
        scan_done.set()
        _ACTIVE_SCAN_LEASE_LOST.reset(ctx_token)
        try:
            await renew_task
        except Exception:
            logger.warning("[dormant] scan lease renewal task ended with error")
        try:
            cache.release_lock(lock_key, token)
        except Exception as exc:
            logger.warning(
                "[dormant] release_lock failed lock=%s error=%s",
                lock_key,
                exc,
            )
