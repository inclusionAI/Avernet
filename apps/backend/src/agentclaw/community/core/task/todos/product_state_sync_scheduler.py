"""Distributed periodic scheduler for Product Todo state synchronization."""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.product_state_sync_service import (
    TodoProductStateSyncService,
)
from agentclaw.community.di.todo_config import TodoStateSyncConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin

_LOCK_KEY = "todo:product-state-sync"


class TodoProductStateSyncScheduler(LifecycleBase):
    """Persist runtime state and retry notifications while one process owns it."""

    def __init__(
        self,
        sync: TodoProductStateSyncService,
        cache: CachePlugin,
        config: TodoStateSyncConfig,
    ) -> None:
        self._sync = sync
        self._cache = cache
        self._config = config
        self._logger = get_logger()
        self._started = False
        self._loop_task: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        if self._started:
            return
        if not self._config.enabled:
            self._logger.info("[todo][state-sync] scheduler disabled")
            return
        self._started = True
        self._loop_task = asyncio.create_task(self._loop())
        self._logger.info(
            "[todo][state-sync] scheduler started interval=%ss batch=%s",
            self._config.interval,
            self._config.batch_size,
        )

    async def shutdown(self) -> None:
        self._started = False
        loop_task = self._loop_task
        self._loop_task = None
        if loop_task is not None and not loop_task.done():
            loop_task.cancel()
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
        self._logger.info("[todo][state-sync] scheduler stopped")

    async def _loop(self) -> None:
        while self._started:
            await asyncio.sleep(
                self._config.interval
                + random.uniform(0, self._config.interval_jitter)
            )
            if not self._started:
                return
            try:
                result = await self.run_once()
                self._logger.info("[todo][state-sync] tick result=%s", result)
            except Exception as exc:  # noqa: BLE001 - keep the lifecycle alive
                self._logger.error("[todo][state-sync] tick failed: %s", exc)

    async def run_once(self) -> dict[str, Any]:
        token = await asyncio.to_thread(
            self._cache.acquire_lock_strict,
            _LOCK_KEY,
            self._config.lock_ttl,
        )
        if token is None:
            return {"status": "lock_held"}
        try:
            summary, failures = await self._sync.execute_once(
                now=datetime.now(timezone.utc),
                batch_size=self._config.batch_size,
            )
        finally:
            released = await asyncio.to_thread(
                self._cache.release_lock,
                _LOCK_KEY,
                token,
            )
            if not released:
                self._logger.warning("[todo][state-sync] lease release failed or expired")
        return {"status": "executed", **summary, "failed_todos": list(failures)}


__all__ = ["TodoProductStateSyncScheduler"]
