"""Distributed scheduler for incremental Todo progress summaries."""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.progress_projection_service import (
    TodoProgressProjectionService,
)
from agentclaw.community.di.todo_config import TodoProgressProjectionConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env

_LOCK_KEY = "todo:progress-projection"
_SCAN_CURSOR_KEY = "todo:progress-projection:scan-cursor"


class TodoProgressProjectionScheduler(LifecycleBase):
    """Refresh only active Product stages while one process owns the lease."""

    def __init__(
        self,
        projection: TodoProgressProjectionService,
        cache: CachePlugin,
        config: TodoProgressProjectionConfig,
    ) -> None:
        self._projection = projection
        self._cache = cache
        self._config = config
        self._logger = get_logger()
        self._started = False
        self._loop_task: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        if self._started:
            return
        if not self._config.enabled:
            self._logger.info("[todo][progress-projection] scheduler disabled")
            return
        self._started = True
        self._loop_task = asyncio.create_task(self._loop())
        self._logger.info(
            "[todo][progress-projection] scheduler started interval=%ss batch=%s",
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
        self._logger.info("[todo][progress-projection] scheduler stopped")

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
                self._logger.info(
                    "[todo][progress-projection] tick result=%s",
                    result,
                )
            except Exception as exc:  # noqa: BLE001 - keep the lifecycle alive
                self._logger.error("[todo][progress-projection] tick failed: %s", exc)

    async def run_once(self) -> dict[str, Any]:
        token = await asyncio.to_thread(
            self._cache.acquire_lock_strict,
            _LOCK_KEY,
            self._config.lock_ttl,
        )
        if token is None:
            return {"status": "lock_held"}
        try:
            offset = self._load_scan_offset()
            summary, failures = await self._projection.execute_once(
                now=datetime.now(timezone.utc),
                batch_size=self._config.batch_size,
                message_limit=self._config.message_limit,
                offset=offset,
            )
            self._save_scan_offset(summary.get("next_offset", 0))
        finally:
            released = await asyncio.to_thread(
                self._cache.release_lock,
                _LOCK_KEY,
                token,
            )
            if not released:
                self._logger.warning(
                    "[todo][progress-projection] lease release failed or expired"
                )
        return {"status": "executed", **summary, "failed_todos": list(failures)}

    def _scan_cursor_key(self) -> str:
        return f"{_SCAN_CURSOR_KEY}:{get_current_env()}:{get_current_avernet_tenant()}"

    def _load_scan_offset(self) -> int:
        try:
            value = self._cache.get_json(self._scan_cursor_key())
        except Exception as exc:  # noqa: BLE001 - fall back to a full pass
            self._logger.warning(
                "[todo][progress-projection] scan cursor read failed: %s", exc
            )
            return 0
        if not isinstance(value, dict):
            return 0
        offset = value.get("offset")
        return offset if type(offset) is int and offset >= 0 else 0

    def _save_scan_offset(self, offset: int) -> None:
        try:
            self._cache.set_json(self._scan_cursor_key(), {"offset": offset})
        except Exception as exc:  # noqa: BLE001 - next tick restarts safely
            self._logger.warning(
                "[todo][progress-projection] scan cursor write failed: %s", exc
            )


__all__ = ["TodoProgressProjectionScheduler"]
