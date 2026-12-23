"""Publish retry sweep task.

Detects in-flight device publish records that have outrun their attempt
window and routes them back through the publish service orchestrator, so
timeout-driven retries advance without a client polling for progress.

The same tick also releases publishes that are queued behind another publish
(a DESTROY accepted while a CREATE/UPDATE/SCALE is still running). That wake-up
is normally in-process, so this pass exists for the restart/exception window:
without it a queued DESTROY would wait forever and its Bot could never be
deleted.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from secbaas.community.core.service.distributed_lock import DistributedLockService
from secbaas.community.core.utils.env_utils import get_current_env
from secbaas.community.logger import get_logger

if TYPE_CHECKING:
    from secbaas.community.core.repository.publish_record import (
        PublishRecordRepository,
    )
    from secbaas.community.core.service.publish_manage import PublishService

log = get_logger("core-scheduler")


@dataclass
class PublishRetrySweepConfig:
    enabled: bool = True
    lock_name: str = "publish_retry_sweep_lock"
    lock_expire_seconds: int = 240
    cron_interval_seconds: int = 60
    attempt_timeout_seconds: int = 1800
    batch_limit: int = 100
    dry_run: bool = False


class PublishRetrySweepTask:
    """Advance timed-out publish attempts via the publish service orchestrator."""

    def __init__(
        self,
        config: PublishRetrySweepConfig,
        lock_service: DistributedLockService,
        record_repo: PublishRecordRepository,
        publish_service: PublishService,
    ) -> None:
        self._config = config
        self._lock_service = lock_service
        self._record_repo = record_repo
        self._publish_service = publish_service

    @property
    def name(self) -> str:
        return "publish_retry_sweep"

    @property
    def interval_seconds(self) -> int:
        return self._config.cron_interval_seconds

    async def _sweep_queued_publishes(self, env: str) -> None:
        """Release publishes queued behind a now-terminal blocker.

        A DESTROY accepted while another publish of the same Bot was still
        running is created with ``extra_config["wait_for_publish_id"]`` and must
        not execute until that blocker is terminal. The terminal write wakes the
        queue in-process, so this pass covers a restart or failure between that
        write and the wake-up: without it a queued DESTROY would wait forever
        and its Bot could never be deleted. It also force-resolves a blocker
        that outlived the publish-level timeout.
        """
        try:
            queued = await self._publish_service.sweep_waiting_publishes(
                env=env,
                limit=self._config.batch_limit,
            )
        except Exception:
            log.exception("[PublishRetrySweep] Queued publish sweep failed")
            return
        if queued.get("scanned"):
            log.info(
                "[PublishRetrySweep] Queued publishes: scanned=%s "
                "dispatched=%s resolved_blockers=%s",
                queued.get("scanned"),
                queued.get("dispatched"),
                queued.get("resolved_blockers"),
            )

    async def run(self) -> None:
        start_time = time.monotonic()

        if not self._config.enabled:
            log.info("[PublishRetrySweep] Disabled, skipping")
            return
        if self._config.dry_run:
            log.info("[PublishRetrySweep] DRY_RUN mode - skipping")
            return

        env = get_current_env()

        with self._lock_service.try_lock(
            lock_name=self._config.lock_name,
            expire_seconds=self._config.lock_expire_seconds,
            block=False,
        ) as lock:
            if not lock.acquired:
                log.info(
                    "[PublishRetrySweep] Lock %s not acquired, skipping",
                    self._config.lock_name,
                )
                return

            stale = self._record_repo.list_stale_processing_records_across_tenants(
                timeout_seconds=self._config.attempt_timeout_seconds,
                env=env,
            )
            retried = 0
            settled = 0
            if stale:
                log.warning(
                    "[PublishRetrySweep] Found %s stale in-flight records",
                    len(stale),
                )
                for record in stale[: self._config.batch_limit]:
                    try:
                        started = await self._publish_service.sweep_record_attempt(
                            record=record, tenant=record.tenant
                        )
                    except Exception:
                        log.exception(
                            "[PublishRetrySweep] Failed to sweep record=%s",
                            record.id,
                        )
                        continue
                    if started:
                        retried += 1
                    else:
                        settled += 1

                log.info(
                    "[PublishRetrySweep] Completed: retried=%s settled=%s "
                    "stale=%s duration=%.2fs",
                    retried,
                    settled,
                    len(stale),
                    time.monotonic() - start_time,
                )
            else:
                log.info("[PublishRetrySweep] No stale in-flight records")

            # Publishes queued behind another publish are released by an
            # in-process wake-up when their blocker turns terminal; this pass is
            # the recovery path when that wake-up was lost.
            await self._sweep_queued_publishes(env)
