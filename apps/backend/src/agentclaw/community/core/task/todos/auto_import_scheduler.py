"""Distributed scheduler that delegates Dima scans to scheduler Bots."""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.repository.protocols.task.todo_auto_imports import (
    TodoAutoImportRepositoryProtocol,
)

from agentclaw.community.core.task.todos.auto_import_bot_dispatch import (
    TodoAutoImportBotDispatchProtocol,
)
from agentclaw.community.core.task.todos.auto_import_models import (
    TodoAutoImportTriggerStatus,
)
from agentclaw.community.di.todo_config import TodoAutoImportSchedulerConfig
from agentclaw.community.kernel.lifecycle import LifecycleBase
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.cache import CachePlugin

_LOCK_KEY = "todo:auto-import:scheduler"


def _dispatch_exc_detail(exc: BaseException) -> str:
    """Format ``exc`` with its full cause chain and any request URL.

    The deployed OpenAPI httpx client runs under a send-hook wrapper that
    re-raises transport failures as a wrapper type with a bare message (see
    docs/diagnostics/httpx-send-hook-wrapper.md); the real failure class and
    the request URL survive on the cause chain. Surface every level here —
    a bare ``%s`` of the top exception hides the underlying transport class
    and makes dispatched-rule failures impossible to root-cause from logs.
    """
    parts: list[str] = [f"{type(exc).__name__}: {exc}"]
    seen: set[int] = {id(exc)}
    request_url: str | None = None
    entry: BaseException = exc
    while True:
        # ``httpx`` errors raise ``RuntimeError`` from ``.request`` when no
        # request was attached (e.g. a connect timeout before any request
        # object exists), so reading the URL is best-effort only.
        try:
            request = getattr(entry, "request", None)
            url = getattr(request, "url", None)
        except (AttributeError, RuntimeError):
            url = None
        if url is not None and request_url is None:
            request_url = str(url)
        nxt: BaseException | None = entry.__cause__ or entry.__context__
        if nxt is None or id(nxt) in seen:
            break
        seen.add(id(nxt))
        parts.append(f"caused by {type(nxt).__name__}: {nxt}")
        entry = nxt
    if request_url is not None:
        parts.append(f"request={request_url}")
    return " | ".join(parts)


class TodoAutoImportScheduler(LifecycleBase):
    """Trigger due rules while only one process owns the backend lease."""

    def __init__(
        self,
        repository: TodoAutoImportRepositoryProtocol,
        dispatch: TodoAutoImportBotDispatchProtocol,
        cache: CachePlugin,
        config: TodoAutoImportSchedulerConfig,
    ) -> None:
        self._repository = repository
        self._dispatch = dispatch
        self._cache = cache
        self._config = config
        self._logger = get_logger()
        self._started = False
        self._loop_task: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        if self._started:
            return
        if not self._config.enabled:
            self._logger.info("[todo][auto-import] scheduler disabled")
            return
        self._started = True
        self._loop_task = asyncio.create_task(self._loop())
        self._logger.info(
            "[todo][auto-import] scheduler started interval=%ss batch=%s",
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
        self._logger.info("[todo][auto-import] scheduler stopped")

    async def _loop(self) -> None:
        while self._started:
            await asyncio.sleep(
                self._config.interval + random.uniform(0, self._config.interval_jitter)
            )
            if not self._started:
                return
            try:
                result = await self.run_once()
                self._logger.info(
                    "[todo][auto-import] tick result=%s",
                    result,
                )
            except Exception as exc:  # noqa: BLE001 - one tick must not kill the loop
                self._logger.error("[todo][auto-import] tick failed: %s", exc)

    async def run_once(self) -> dict[str, Any]:
        token = await asyncio.to_thread(
            self._cache.acquire_lock_strict,
            _LOCK_KEY,
            self._config.lock_ttl,
        )
        if token is None:
            return {"status": "lock_held", "dispatched": 0, "failed": 0}

        now = datetime.now(timezone.utc)
        rules = await asyncio.to_thread(
            self._repository.list_due_rules,
            now=now,
            limit=self._config.batch_size,
        )
        dispatched = 0
        failed = 0
        try:
            for rule in rules:
                try:
                    await self._dispatch.dispatch(rule, now=now)
                    status = TodoAutoImportTriggerStatus.DISPATCHED
                    dispatched += 1
                except Exception as exc:  # noqa: BLE001 - isolate one rule
                    status = TodoAutoImportTriggerStatus.FAILED
                    failed += 1
                    self._logger.error(
                        "[todo][auto-import] rule=%s dispatch failed: %s",
                        rule.rule_id,
                        _dispatch_exc_detail(exc),
                    )
                await asyncio.to_thread(
                    self._repository.mark_trigger_result,
                    rule_id=rule.rule_id,
                    triggered_at=now,
                    status=status,
                )
        finally:
            released = await asyncio.to_thread(
                self._cache.release_lock,
                _LOCK_KEY,
                token,
            )
            if not released:
                self._logger.warning(
                    "[todo][auto-import] lease release failed or expired"
                )
        return {
            "status": "executed",
            "due": len(rules),
            "dispatched": dispatched,
            "failed": failed,
        }


__all__ = ["TodoAutoImportScheduler"]
