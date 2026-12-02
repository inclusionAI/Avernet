"""Distributed recovery loop for in-flight Todo Product interactions."""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.repository.protocols.task.todo_product_interactions import (
    TodoProductInteractionRepositoryProtocol,
)
from agentclaw.community.di.todo_config import TodoProductInteractionConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin

_LOCK_KEY = "todo:product-interaction-timeout"


class TodoProductInteractionTimeoutScheduler(LifecycleBase):
    """Finalize rows that can no longer be actively delivered.

    The in-process delivery task owns the fast timeout path. This sweeper covers
    process restarts, lost background tasks and multi-instance hand-offs, so a
    persisted interaction can never remain ``processing`` forever.
    """

    def __init__(
        self,
        repository: TodoProductInteractionRepositoryProtocol,
        cache: CachePlugin,
        config: TodoProductInteractionConfig,
    ) -> None:
        self._repository = repository
        self._cache = cache
        self._config = config
        self._logger = get_logger()
        self._started = False
        self._loop_task: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        if self._started:
            return
        if not self._config.enabled:
            self._logger.info("[todo][product-interaction] timeout sweeper disabled")
            return
        self._started = True
        self._loop_task = asyncio.create_task(self._loop())
        self._logger.info(
            "[todo][product-interaction] timeout sweeper started interval=%ss timeout=%ss",
            self._config.sweep_interval,
            self._config.delivery_timeout_secs,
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
        self._logger.info("[todo][product-interaction] timeout sweeper stopped")

    async def _loop(self) -> None:
        while self._started:
            await asyncio.sleep(self._config.sweep_interval + random.uniform(0, 3))
            if not self._started:
                return
            try:
                result = await self.run_once()
                if result["expired"]:
                    self._logger.info(
                        "[todo][product-interaction] expired interactions=%s",
                        result["expired"],
                    )
            except Exception as exc:  # noqa: BLE001 - keep the lifecycle alive
                self._logger.error(
                    "[todo][product-interaction] sweep failed: %s", exc
                )

    async def run_once(self) -> dict[str, Any]:
        token = await asyncio.to_thread(
            self._cache.acquire_lock_strict,
            _LOCK_KEY,
            self._config.sweep_lock_ttl,
        )
        if token is None:
            return {"status": "lock_held", "expired": 0}
        try:
            expired = await asyncio.to_thread(
                self._repository.expire_stale_interactions,
                timeout_secs=self._config.delivery_timeout_secs,
                limit=self._config.sweep_batch_size,
                now=datetime.now(timezone.utc).replace(tzinfo=None),
            )
        finally:
            released = await asyncio.to_thread(
                self._cache.release_lock,
                _LOCK_KEY,
                token,
            )
            if not released:
                self._logger.warning(
                    "[todo][product-interaction] lease release failed or expired"
                )
        return {"status": "executed", "expired": len(expired)}


__all__ = ["TodoProductInteractionTimeoutScheduler"]
