"""Publish workflow orchestration service.

Manages Bot lifecycle changes through multi-stage deployment pipelines
with approval gates and rolling updates. Per D-01, D-01a, D-07.
"""

from __future__ import annotations

import asyncio
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from secbaas.community.core.repository.bot import BotRecord
    from secbaas.community.core.repository.publish import PublishRecord

from secbaas.community.api.bot_manage import BotManageService, BotStatus
from secbaas.community.api.bot_runtime import BotNotFoundError
from secbaas.community.api.device_manage import DeviceService
from secbaas.community.api.publish_manage import (
    DEFAULT_CALLBACK_TIMEOUT_SECONDS,
    DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS,
    BatchDeviceProgress,
    BatchResult,
    BatchStatus,
    BotPublishSummary,
    DeviceCallbackRequest,
    DeviceOperationResult,
    DrainResult,
    ProgressSummary,
    ProgressTimeline,
    PublishBatchConfig,
    PublishConfig,
    PublishConflictError,
    PublishEventType,
    PublishNotFoundError,
    PublishProgressResponse,
    PublishRecordResult,
    PublishResponse,
    PublishService,
    PublishStage,
    PublishStatus,
    PublishType,
    RestartScope,
    StageConfig,
    StageProgress,
    serialize_hook_result,
)
from secbaas.community.api.template_manage import DeviceTemplateManageService
from secbaas.community.core.repository.bot import (
    BotRecordConflictError,
    BotRepository,
)
from secbaas.community.core.repository.bot_device_rel import (
    BotDeviceRelRepository,
)
from secbaas.community.core.repository.bot_session import BotSessionRepository
from secbaas.community.core.repository.device import (
    DeviceRepository,
)
from secbaas.community.core.repository.publish import (
    PublishRepository,
)
from secbaas.community.core.repository.publish_batch import (
    PublishBatchRecord,
    PublishBatchRepository,
)
from secbaas.community.core.repository.publish_record import (
    PublishRecordRecord,
    PublishRecordRepository,
)
from secbaas.community.core.service.paas import is_paas_mock_mode
from secbaas.community.core.utils.env_utils import get_current_env
from secbaas.community.core.utils.provision_retry import attempt_started_at
from secbaas.community.logger import get_logger

from ._publish_retry_orchestrator import (
    DEFAULT_MAX_MANUAL_RETRIES,
    PublishAttemptOrchestrator,
    _retry_field,
    is_cleanup_record,
)

logger = get_logger("core-service")

_BOT_PUBLISH_LOCK_EXPIRE_SECONDS = 300

# Detached observer pre-check tasks: kept alive until completion so the
# event loop does not garbage-collect them mid-flight. The set is best-effort
# and not awaited at shutdown — on_pre_check is advisory and observe-only.
_CF_PRE_CHECK_TASKS: set[Any] = set()


@runtime_checkable
class PublishLockService(Protocol):
    """Minimal lock surface required to serialize publish creation per bot."""

    def try_lock(
        self,
        lock_name: str,
        lock_holder: str | None = ...,
        expire_seconds: int | None = ...,
        block: bool = ...,
        block_timeout: float | None = ...,
    ) -> AbstractContextManager[Any]:
        """Return a context manager yielding a lock object with ``.acquired``."""
        ...


@dataclass
class _NoOpLock:
    acquired: bool = True


class _NoOpLockService:
    """Lock stand-in used when no distributed lock is wired.

    Concurrency safety then rests entirely on the ``baas_bot`` unique key via
    ``try_insert_pending_bot``; the lock only upgrades the concurrent
    same-type UPDATE response from a conflict error to the existing publish.
    """

    @contextmanager
    def try_lock(self, *_args: Any, **_kwargs: Any) -> Any:
        yield _NoOpLock()


class _NoopChangeFlowObserver:
    """ChangeFlow observer stand-in used when no observer is wired.

    Mirrors ``_NoOpLockService``: core must not import plugins, so a local
    no-op keeps DefaultPublishService constructible without a DI-provided
    observer. The DI container always injects the configured Selector impl
    (community NoopChangeFlowObserver / enterprise ProdChangeFlowObserver),
    so this default only guards direct test construction.
    """

    async def on_register(self, ctx: Any) -> str | None:  # noqa: ARG002
        return None

    async def on_pre_check(self, ctx: Any) -> None:  # noqa: ARG002
        return None

    async def on_batch_result(self, ctx: Any) -> None:  # noqa: ARG002
        return None

    async def on_publish_terminal(self, ctx: Any) -> None:  # noqa: ARG002
        return None


def _extra_config_to_publish_config(
    extra_config: dict[str, Any] | None,
) -> PublishConfig | None:
    """Convert extra_config dict to PublishConfig model."""
    if extra_config:
        return PublishConfig.model_validate(extra_config)
    return None


def terminal_eligible_devices(devices: list[Any]) -> list[Any]:
    """Select the devices a terminal publish (DESTROY/STOP) must tear down.

    ``RELEASED`` is the only status whose provider resource is already gone
    (ADR-0004: "container destroyed, PaaS DESTROYED"), so it is the only
    status excluded. Every other status - ``ACTIVE``, ``PENDING``, ``FAILED``,
    ``STOPPED``, ``OFFLINE``, ``UPDATING`` - may still hold a sandbox, a
    half-provisioned container, or a provider record, and is therefore a
    legitimate teardown target.

    This is deliberately broader than the ``ACTIVE``-only rule used by
    CREATE/UPDATE/SCALE publishes: residue left behind by an earlier failed
    publish must not block a later DESTROY of the same bot. Both
    ``create_publish`` (Step 2.5 batch sizing) and
    ``_create_device_records_for_publish`` (record creation) call this so the
    batch plan and the device-record selection can never disagree.
    """
    from secbaas.community.api.device_manage import DeviceStatus

    excluded = DeviceStatus.RELEASED.value
    return sorted(
        [d for d in devices if d.status != excluded],
        key=lambda d: d.id,
    )


@dataclass
class BatchConfig:
    """Internal batch configuration for stage generation."""

    batch_index: int
    stage: str
    batch_capacity: int
    cooldown_seconds: int
    device_count: int


_TERMINAL_PUBLISH_STATUSES: frozenset[str] = frozenset(
    {
        PublishStatus.SUCCESS.value,
        PublishStatus.FAILED.value,
        PublishStatus.REJECTED.value,
        PublishStatus.REVOKED.value,
    }
)
"""Statuses after which a publish can never execute again.

Kept as an explicit set instead of a helper on the enum because the same
literal list is what the repository filters on (``NOT IN ...``); the two must
never drift.
"""


class DefaultPublishService(PublishAttemptOrchestrator, PublishService):
    """Bot publish workflow orchestration service.

    State Machine Overview:
        Publish documents progress through states: PENDING → ACTIVE → APPROVING → SUCCESS
        Terminal states: REJECTED, FAILED, SUCCESS, REVOKED
        See PublishStatus enum for full transition table.

    Pipeline Stages by PublishType (Per D-01, D-01a):
        - CREATE/UPDATE: PREPUB → GRAY → PROD_FIRST_BATCH → PROD_OTHER_BATCH → SUCCESS
        - RESTART: PROD_FIRST_BATCH → PROD_OTHER_BATCH → SUCCESS
        - SCALE_UP/SCALE_DOWN/DESTROY: Direct execution (single batch, no stage gates)

    Key Features:
        - Stage gates with approval (pause_for_approval)
        - Auto-compact for small device counts
        - Batch execution with cooldown periods
        - Concurrent publish prevention per bot
    """

    def __init__(
        self,
        bot_repo: BotRepository,
        device_repo: DeviceRepository,
        rel_repo: BotDeviceRelRepository,
        session_repo: BotSessionRepository,
        publish_repo: PublishRepository,
        batch_repo: PublishBatchRepository,
        publish_record_repo: PublishRecordRepository,
        template_service: DeviceTemplateManageService,
        bot_service: BotManageService,
        device_service: DeviceService,
        lock_service: PublishLockService | None = None,
        cf_observer: Any | None = None,
    ) -> None:
        """Initialize with injected dependencies."""
        self._lock_service: PublishLockService = lock_service or _NoOpLockService()
        self._cf_observer: Any = cf_observer or _NoopChangeFlowObserver()
        logger.info(
            "[changeflow] ChangeFlowObserver loaded: %s (cf_observer=%s)",
            type(self._cf_observer).__name__,
            cf_observer is not None,
        )
        self._bot_repo = bot_repo
        self._device_repo = device_repo
        self._rel_repo = rel_repo
        self._session_repo = session_repo
        self._publish_repo = publish_repo
        self._publish_batch_repo = batch_repo
        self._publish_record_repo = publish_record_repo
        self._template_service = template_service
        self._bot_service = bot_service
        self._device_service = device_service

    # ====================================================================
    # PUBLISH QUEUE (DESTROY accepted while another publish is in flight)
    # ====================================================================
    @staticmethod
    def _is_auto_approved(publish_record: PublishRecord) -> bool:
        """Whether this publish is meant to run without a human gate.

        Only an auto-approved queued publish is released automatically. A queued
        publish without ``auto_approve`` still requires its approval, so
        releasing it from the sweeper would let scheduled work approve work
        that an operator never approved; it stays PENDING and a later manual
        approve succeeds instead of conflicting.
        """
        return bool((publish_record.extra_config or {}).get("auto_approve"))

    def _blocking_publish(
        self, publish_record: PublishRecord, tenant: str, env: str
    ) -> PublishRecord | None:
        """Return the publish this one is queued behind, while it is running.

        ``extra_config["wait_for_publish_id"]`` is only ever written by
        ``_create_publish_locked`` when a DESTROY is accepted during another
        publish of the same Bot. ``None`` means "no queue, or the queue is
        released" — both are permission to execute, so callers do not have to
        distinguish them.
        """
        wait_for = (publish_record.extra_config or {}).get("wait_for_publish_id")
        if not isinstance(wait_for, int):
            return None
        blocker = self._publish_repo.get_by_id(wait_for, tenant, env)
        if blocker is None:
            # The blocker was soft-deleted: nothing left to wait for. Releasing
            # is the safe direction — the sweeper resolves genuinely stuck
            # blockers, and a missing row is not one of them.
            return None
        if blocker.status in _TERMINAL_PUBLISH_STATUSES:
            return None
        return blocker

    @staticmethod
    def _queue_destroy_behind(active_publish: PublishRecord, age: timedelta) -> int:
        """Accept — instead of refusing — a DESTROY during a running publish.

        A delete must never be refused because another publish for the same Bot
        is still running: the caller has no other way to remove the Bot, and
        refusing leaves a sandbox nobody owns once the in-flight publish starts
        it (observed on the simulator: DELETE → 409, release swallowed, CREATE
        finished afterwards, sandbox alive forever). The DESTROY is created
        normally and gated on this id instead.

        Planning stays valid at creation time: CREATE device rows already exist
        (create_bot materialises them) and SCALE_UP materialises its devices
        during create_publish, so only device *status* moves while queued — and
        every non-RELEASED status is terminal-eligible, while an already
        released device destroys as an idempotent no-op.
        """
        logger.warning(
            f"Queueing {PublishType.DESTROY.value} behind in-flight "
            f"{active_publish.publish_type} publish {active_publish.id}: "
            f"existing_type={active_publish.publish_type}, "
            f"existing_id={active_publish.id}, "
            f"age={age.total_seconds():.0f}s"
        )
        return active_publish.id

    @staticmethod
    def _mark_publish_queued(
        extra_config: dict[str, Any],
        queued_behind_publish_id: int | None,
        bot_id: int,
        publish_type: PublishType,
    ) -> None:
        """Record the queue in the config that is about to be inserted.

        Service-layer key, not caller input: written here so it lands in the
        same insert as the rest of the config, and read only by the execution
        gate. An operator-supplied value is overwritten by this assignment on
        the queueing path and by nothing else.
        """
        if queued_behind_publish_id is None:
            return
        extra_config["wait_for_publish_id"] = queued_behind_publish_id
        logger.info(
            f"Publish for bot_id={bot_id} type={publish_type.value} queued "
            f"behind publish {queued_behind_publish_id}; it will not execute "
            f"until that publish reaches a terminal status"
        )

    async def _hold_queued_publish(
        self, publish_record: PublishRecord, tenant: str, env: str, origin: str
    ) -> PublishResponse | None:
        """Gate a queued publish, or stamp the status its release implies.

        Returns the unchanged response while the blocker is still running: the
        caller must not write a status then, because staying PENDING is what
        lets the auto-approve loop re-check instead of burning the queue. Once
        the blocker is terminal the queue is released and ``None`` lets the
        caller proceed normally.
        """
        blocker = self._blocking_publish(publish_record, tenant, env)
        if blocker is not None:
            logger.info(
                f"[{origin}] publish_id={publish_record.id} is queued behind "
                f"publish {blocker.id} (type={blocker.publish_type}, "
                f"status={blocker.status}); not executing yet"
            )
            return await self._refresh_publish_response(tenant, publish_record.id)
        if (publish_record.extra_config or {}).get("wait_for_publish_id") is not None:
            self._release_queue_marker(publish_record, tenant, env, origin)
        return None

    def _refuse_queued_execution(
        self, publish_record: PublishRecord, tenant: str, env: str
    ) -> DrainResult | None:
        """Refuse to dispatch device work while the blocker still runs.

        Defense in depth: ``_hold_queued_publish`` already gates the transition,
        but a queued publish must never reach its batches even if it somehow
        became ACTIVE. ``None`` means the publish may execute.
        """
        blocker = self._blocking_publish(publish_record, tenant, env)
        if blocker is None:
            return None
        logger.warning(
            f"[execute_stage] publish_id={publish_record.id} is queued behind "
            f"publish {blocker.id} (type={blocker.publish_type}, "
            f"status={blocker.status}); refusing to execute"
        )
        return DrainResult(
            success=False,
            sessions_remaining=0,
            duration_seconds=0.0,
            timeout_reached=False,
        )

    def _release_queue_marker(
        self, publish_record: PublishRecord, tenant: str, env: str, origin: str
    ) -> None:
        """Report — and propagate the status implied by — a released queue.

        ``destroy_bot`` deliberately does not stamp DESTROYING while a DESTROY
        is queued: the Bot is still being created/updated at that point, and
        stamping DESTROYING would let an in-flight publish's completion
        overwrite a status that no longer reflects reality. The transition
        happens here instead, immediately before the queued publish runs.
        """
        if publish_record.publish_type != PublishType.DESTROY.value:
            return
        try:
            self._bot_repo.update_status(
                bot_id=publish_record.bot_id,
                tenant=tenant,
                env=env,
                status=BotStatus.DESTROYING.value,
                modifier=publish_record.modifier or origin,
            )
            logger.info(
                f"[{origin}] queued publish {publish_record.id} released; "
                f"bot {publish_record.bot_id} → DESTROYING"
            )
        except Exception:
            logger.warning(
                f"[{origin}] failed to set bot {publish_record.bot_id} DESTROYING "
                f"before executing queued publish {publish_record.id}",
                exc_info=True,
            )

    def _publishes_queued_behind(
        self, blocker_publish_id: int, *, tenant: str, env: str
    ) -> list[PublishRecord]:
        """Auto-approved publishes that wait on ``blocker_publish_id``.

        Empty unless the blocker already reached a terminal status. Enumeration
        never raises: it runs after the write that ended the blocker, which must
        not fail because a follower could not be read — the sweeper re-derives
        the same set from the database.

        ``*_including_deleted``: an UPDATE publish transfers the devices to the
        new generation and soft-deletes the source bot record, so the plain
        lookups would find neither the blocker's own bot nor the generations a
        waiter may live on.
        """
        try:
            blocker = self._publish_repo.get_by_id(blocker_publish_id, tenant, env)
            if blocker is None or blocker.status not in _TERMINAL_PUBLISH_STATUSES:
                return []
            bot = self._bot_repo.get_by_id_including_deleted(
                blocker.bot_id, tenant, env
            )
            if bot is None:
                return []
            generation_ids = [
                r.id
                for r in self._bot_repo.list_by_bot_uuid_including_deleted(
                    bot.bot_uuid, tenant, env
                )
            ]
            return [
                p
                for p in self._publish_repo.list_active_by_bot_ids(
                    generation_ids, tenant, env
                )
                if (p.extra_config or {}).get("wait_for_publish_id")
                == blocker_publish_id
                and self._is_auto_approved(p)
            ]
        except Exception:
            logger.warning(
                f"[publish-queue] could not enumerate publishes queued behind "
                f"publish {blocker_publish_id}",
                exc_info=True,
            )
            return []

    async def _dispatch_publishes_waiting_on(
        self, tenant: str, env: str, blocker_publish_id: int, operator: str
    ) -> int:
        """Release every publish queued behind ``blocker_publish_id``.

        Called after a terminal status write, so a DESTROY accepted during a
        CREATE/UPDATE/SCALE starts within seconds of the blocker finishing
        instead of waiting for the next sweep. A follower that fails to release
        is logged, not raised: the sweep retries it.
        """
        dispatched = 0
        for waiter in self._publishes_queued_behind(
            blocker_publish_id, tenant=tenant, env=env
        ):
            try:
                await self.approve_stage(
                    tenant=tenant,
                    publish_id=waiter.id,
                    operator=operator,
                    _called_internally=True,
                )
                dispatched += 1
            except Exception:
                logger.exception(
                    f"[publish-queue] failed to release queued publish {waiter.id} "
                    f"(blocker={blocker_publish_id}); the sweep will retry"
                )
        if dispatched:
            logger.info(
                f"[publish-queue] released {dispatched} publish(es) queued behind "
                f"publish {blocker_publish_id}"
            )
        return dispatched

    async def _resolve_stalled_publish(
        self,
        publish_record: PublishRecord,
        *,
        tenant: str,
        env: str,
        operator: str,
        reason: str,
    ) -> bool:
        """Force a non-terminal publish that outlived its timeout to FAILED.

        Shared by the create-path stale classifier and the queue sweeper so a
        stalled publish is resolved identically wherever it is noticed: timed-out
        records first (which is what makes the device rows settle), then the
        terminal status, then the ChangeFlow hook. Callers check staleness; this
        only refuses a publish that already reached a terminal status. ``env``
        is threaded in so this helper adds no environment read of its own.
        """
        if publish_record.status in _TERMINAL_PUBLISH_STATUSES:
            return False
        await self._check_and_handle_timeout(publish_record, tenant)
        if publish_record.publish_type == PublishType.UPDATE.value:
            # Abandon the still-PENDING clone before the terminal FAILED write
            # (design D2), so the next publish's clone reservation cannot
            # collide with the leaked slot. A cleanup error surfaces: the stale
            # publish stays non-terminal.
            self._cleanup_pending_clone_on_update_failure(
                tenant=tenant,
                publish_id=publish_record.id,
                operator=operator,
            )
        self._publish_repo.update_status(
            publish_id=publish_record.id,
            tenant=tenant,
            env=env,
            status=PublishStatus.FAILED.value,
            modifier=operator,
        )
        logger.info(
            f"Stalled publish {publish_record.id} auto-resolved to FAILED — "
            f"timed-out records processed and publish marked as FAILED "
            f"(reason={reason})"
        )
        await self._fire_on_publish_terminal(
            tenant=tenant,
            env=env,
            publish_id=publish_record.id,
            status=PublishStatus.FAILED.value,
            reason=reason,
            operator=operator,
            publish_record=publish_record,
        )
        return True

    async def _sweep_waiter(
        self, waiter: PublishRecord, *, env: str, operator: str
    ) -> tuple[bool, bool]:
        """Handle one queued publish; return ``(dispatched, blocker_resolved)``.

        A blocker still non-terminal past the publish-level timeout is
        force-FAILED first — a stuck publish would otherwise keep a delete
        queued forever, which is the leak this queue prevents.
        """
        blocker = self._blocking_publish(waiter, waiter.tenant, env)
        resolved = False
        if blocker is not None:
            stalled_for = self._publish_repo.now() - blocker.gmt_modified
            if stalled_for <= timedelta(seconds=DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS):
                return False, False
            logger.warning(
                f"[publish-queue] blocker {blocker.id} of queued publish "
                f"{waiter.id} has been {blocker.status} for "
                f"{stalled_for.total_seconds():.0f}s "
                f"(threshold={DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS}s); "
                f"auto-resolving it to FAILED"
            )
            try:
                resolved = await self._resolve_stalled_publish(
                    blocker,
                    tenant=waiter.tenant,
                    env=env,
                    operator=operator,
                    reason="queued publish blocker auto-resolved",
                )
            except Exception:
                logger.exception(
                    f"[publish-queue] failed to resolve stalled blocker "
                    f"{blocker.id} of queued publish {waiter.id}"
                )
                return False, False
        if not self._is_auto_approved(waiter):
            return False, resolved
        try:
            await self.approve_stage(
                tenant=waiter.tenant,
                publish_id=waiter.id,
                operator=operator,
                _called_internally=True,
            )
        except Exception:
            logger.exception(
                f"[publish-queue] failed to release queued publish {waiter.id}"
            )
            return False, resolved
        return True, resolved

    async def sweep_waiting_publishes(
        self,
        *,
        env: str,
        limit: int = 200,
        operator: str = "publish_queue_sweep",
    ) -> dict[str, int]:
        """Release queued publishes whose blocker is done (or hopelessly stuck).

        Safety net for ``_dispatch_publishes_waiting_on``: the in-process wake-up
        is lost if the process restarts between the blocker's terminal write and
        the dispatch, so the periodic sweep re-derives the same set from the
        database. ``env`` is threaded in so the sweep adds no environment read.
        """
        scanned = dispatched = resolved = 0
        after_id = 0
        while True:
            page = self._publish_repo.list_non_terminal(
                env=env, after_id=after_id, limit=limit
            )
            if not page:
                break
            after_id = page[-1].id
            for waiter in page:
                wait_for = (waiter.extra_config or {}).get("wait_for_publish_id")
                if not isinstance(wait_for, int):
                    continue
                scanned += 1
                was_dispatched, was_resolved = await self._sweep_waiter(
                    waiter, env=env, operator=operator
                )
                dispatched += int(was_dispatched)
                resolved += int(was_resolved)
            if len(page) < limit:
                break
        return {
            "scanned": scanned,
            "dispatched": dispatched,
            "resolved_blockers": resolved,
        }

    # ====================================================================
    # UTILITY METHODS
    # ====================================================================
    async def _reopen_failed_update(
        self, *, tenant: str, publish_id: int, operator: str
    ) -> bool:
        """Bring a FAILED UPDATE back to ACTIVE so a retry can progress.

        A manual device retry previously only flipped the record to PROCESSING
        and left the publish FAILED, so the retried device's success callback
        had to resurrect the publish afterwards — and whenever that reconcile
        could not prove recovery, the record and its batch read SUCCESS on a
        publish that stayed FAILED. Reopening first removes that ordering: the
        clone is reclaimed, the never-run stages are requeued and the publish
        is ACTIVE before any device reports.

        Returns False when the publish owns a clone that a competing generation
        now holds: the retry must not proceed, since completion would transfer
        relationships onto a clone this publish no longer owns.
        """
        env = get_current_env()
        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            return False
        if publish.status != PublishStatus.FAILED.value:
            return True
        if publish.publish_type != PublishType.UPDATE.value:
            return True

        if not self._reclaim_pending_clone(
            tenant=tenant, publish_id=publish_id, operator=operator
        ):
            return False

        raw = getattr(publish, "extra_config", None)
        config = raw if isinstance(raw, dict) else {}
        restore_to = self._resolve_reconcile_target(config)
        config.pop("failed_from_status", None)
        self._publish_repo.update_publish(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            extra_config=config,
            modifier=operator,
        )
        won = self._publish_repo.update_status(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            status=restore_to,
            modifier=operator,
            expected_status=PublishStatus.FAILED.value,
        )
        if won:
            logger.warning(
                f"[retry] publish_id={publish_id} reopened {restore_to} "
                f"before dispatching the retried device"
            )
        self._reopen_never_run_records(
            tenant=tenant, publish_id=publish_id, operator=operator
        )
        return True

    def _reopen_never_run_records(
        self, *, tenant: str, publish_id: int, operator: str
    ) -> int:
        """Requeue records that stage cleanup failed but never dispatched.

        Stage failure flips every PENDING record of every batch to FAILED so a
        failed publish cannot look partially successful. When the publish
        recovers, the stages that never ran still owe their devices: leaving
        those records FAILED would mark their batches COMPLETED with nothing
        dispatched, so the pipeline would skip work and complete on a lie.

        Only records still tagged as cleanup are reopened; a record that really
        ran and failed is a genuine failure and is left alone. Batches whose
        records are all reopened are put back to PENDING so they dispatch.

        Returns the number of records reopened.
        """
        env = get_current_env()
        record_repo = self._publish_record_repo
        batch_repo = self._publish_batch_repo

        reopened = 0
        touched_batch_ids: set[int] = set()
        reopened_ids: set[int] = set()
        for record in record_repo.list_by_publish_id(publish_id, tenant, env):
            if record.result_status != PublishRecordResult.FAILED.value:
                continue
            if not is_cleanup_record(record):
                continue
            record_repo.update_result(
                record_id=record.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PENDING.value,
                result_message=None,
                modifier=operator,
            )
            reopened_ids.add(record.id)
            if record.batch_id is not None:
                touched_batch_ids.add(record.batch_id)
            reopened += 1

        for batch_id in touched_batch_ids:
            batch = batch_repo.get_by_id(batch_id, tenant, env)
            if batch is None or batch.status != BatchStatus.FAILED.value:
                continue
            # Judge the batch against the state just written: any remaining
            # non-PENDING record means this batch still owes work it cannot
            # dispatch, so it must stay FAILED.
            if any(
                r.result_status != PublishRecordResult.PENDING.value
                and r.id not in reopened_ids
                for r in record_repo.list_by_publish_id_and_batch_id(
                    publish_id, batch_id, tenant, env
                )
            ):
                continue
            batch_repo.update_status(
                batch_id=batch_id,
                tenant=tenant,
                env=env,
                status=BatchStatus.PENDING.value,
                modifier=operator,
            )
            logger.warning(
                f"[reconcile] publish_id={publish_id} reopened batch {batch_id} "
                f"for its never-run devices"
            )

        if reopened:
            logger.warning(
                f"[reconcile] publish_id={publish_id} requeued {reopened} "
                f"never-run record(s)"
            )
        return reopened

    def _cleanup_pending_clone_on_update_failure(
        self,
        tenant: str,
        publish_id: int,
        operator: str,
    ) -> None:
        """Abandon the still-PENDING clone reserved by an UPDATE publish.

        An UPDATE publish reserves its deployment slot by cloning the source
        bot row into a PENDING bot row (create_publish Step 4.5) and recording
        the clone id in ``baas_publish.extra_config["target_bot_id"]``. The
        clone must not stay live once its publish reaches a terminal outcome,
        or it permanently occupies the unique key slot
        (tenant, bot_uuid, env, status=PENDING, is_deleted=0) and every later
        publish for the bot_uuid fails with a duplicate key violation.

        Callers cover every terminal path of an UPDATE publish: stage and
        execution failures (FAILED), the create-time orphan auto-clean and
        stale auto-fail, rejection (REJECTED), revocation (REVOKED), and the
        admin force-success abandonment. Per design D2 the call happens
        BEFORE the terminal status write, so a cleanup failure leaves the
        publish non-terminal and the error surfaces.

        Defensive no-ops: the publish is missing, its extra_config has no
        ``target_bot_id`` pointer (crash window between the clone insert and
        the pointer write), the target row is gone, or the target is no
        longer live PENDING — another terminal path may have resolved it or
        the transfer may have promoted it.

        Also soft-deletes any bot_device_rel rows on the clone (should
        always be zero since device transfer happens only at SUCCESS, but the
        cleanup is harmless and future-proof).
        """
        from secbaas.community.api.bot_manage import BotStatus

        env = get_current_env()
        publish_repo = self._publish_repo
        bot_repo = self._bot_repo
        rel_repo = self._rel_repo

        publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            return

        target_bot_id = (publish_record.extra_config or {}).get("target_bot_id")
        if target_bot_id is None:
            return

        target_bot = bot_repo.get_by_id(target_bot_id, tenant=tenant, env=env)
        if target_bot is None:
            return
        if target_bot.status != BotStatus.PENDING.value:
            return

        try:
            rel_repo.soft_delete_by_bot_id(
                bot_id=target_bot_id,
                tenant=tenant,
                env=env,
                modifier=operator,
            )
        except Exception:
            logger.warning(
                f"[cleanup_pending] Failed to soft-delete device relationships "
                f"for orphan PENDING bot {target_bot_id} (may have none)",
                exc_info=True,
            )

        bot_repo.soft_delete(
            bot_id=target_bot_id,
            tenant=tenant,
            env=env,
            modifier=operator,
        )
        logger.info(
            f"[cleanup_pending] Soft-deleted still-PENDING clone bot {target_bot_id} "
            f"abandoned by UPDATE publish {publish_id} terminal resolution"
        )

    # ====================================================================
    # ChangeFlow observe-only hooks (P1)
    #
    # ChangeFlow records publish facts and returns risk judgements; it never
    # drives the publish. Every call is wrapped so any failure (observer raise,
    # 4xx/5xx, risk verdict) is logged and swallowed — the publish state
    # machine is never altered or blocked. ``register`` persists the returned
    # change_id into ``extra_config["cf"]``; the later batch/terminal hooks
    # read it back and skip themselves when registration did not happen.
    # ====================================================================

    def _read_observer_change_id(
        self, extra_config: dict[str, Any] | None
    ) -> str | None:
        """Return the ChangeFlow change_id persisted for this publish, or None."""
        if not extra_config:
            return None
        cf = extra_config.get("cf")
        if not isinstance(cf, dict):
            return None
        change_id = cf.get("change_id")
        return str(change_id) if change_id else None

    def _persist_observer_extra(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
        extra_config: dict[str, Any],
        modifier: str,
    ) -> None:
        """Persist ``extra_config`` (with cf sub-dict) back to the publish row."""
        try:
            self._publish_repo.update_publish(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                extra_config=extra_config,
                modifier=modifier,
            )
        except Exception:
            logger.warning(
                f"[cf] Failed to persist extra_config for publish {publish_id}",
                exc_info=True,
            )

    async def _fire_on_publish_terminal(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
        status: str,
        reason: str | None = None,
        operator: str | None = None,
        publish_record: Any | None = None,
    ) -> None:
        """Fire the ChangeFlow terminal hook for a publish, non-blocking.

        Called after every terminal status write (SUCCESS / FAILED / REJECTED /
        REVOKED). Reads the persisted ``cf.change_id``; if absent (register did
        not happen or failed) the hook is skipped — CF would have no change to
        close. Marks ``cf.terminal_reported=True`` on success.

        ``publish_record`` lets the caller pass the record it already has so no
        extra ``get_by_id`` round-trip is made (which would disturb mock
        ``side_effect`` sequences in tests); when None the record is fetched.
        """
        try:
            if publish_record is None:
                publish_record = self._publish_repo.get_by_id(publish_id, tenant, env)
            if publish_record is None:
                return
            change_id = self._read_observer_change_id(publish_record.extra_config)
            if not change_id:
                return
            occurred_at = datetime.now()
            from secbaas.community.spi.changeflow import TerminalCtx

            ctx = TerminalCtx(
                publish_id=publish_id,
                change_id=change_id,
                outcome=status,
                reason=reason,
                occurred_at=occurred_at,
            )
            await self._cf_observer.on_publish_terminal(ctx)
            # Mark reported so a later duplicate transition does not double-report.
            extra_config = dict(publish_record.extra_config or {})
            cf = extra_config.setdefault("cf", {})
            if not isinstance(cf, dict):
                cf = {}
                extra_config["cf"] = cf
            cf["terminal_reported"] = True
            self._persist_observer_extra(
                tenant=tenant,
                env=env,
                publish_id=publish_id,
                extra_config=extra_config,
                modifier=operator or "cf-callback",
            )
        except Exception:
            logger.warning(
                f"[cf] on_publish_terminal failed for publish {publish_id}",
                exc_info=True,
            )

    def _collect_publish_batches(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
    ) -> list[dict[str, Any]]:
        """Collect raw BaaS batch rows for the publish observer.

        Returns a list of ``{"batch_index": int (0-based), "stage": str,
        "targets": [device_uuid, ...]}`` entries, one per batch in
        ``batch_index`` order. These are raw BaaS-domain facts; the observer
        maps them onto its wire protocol. Best-effort: any read failure yields
        an empty list so register never blocks the publish.
        """
        batches: list[dict[str, Any]] = []
        try:
            batch_rows = self._publish_batch_repo.list_by_publish_id(
                publish_id, tenant, env
            )
            batch_rows.sort(key=lambda b: b.batch_index)
            record_repo = self._publish_record_repo
            for b in batch_rows:
                records = record_repo.list_by_publish_id_and_batch_id(
                    publish_id, b.id, tenant, env
                )
                targets = [
                    (r.extra_config or {}).get("device_uuid")
                    for r in records
                    if (r.extra_config or {}).get("device_uuid")
                ]
                batches.append(
                    {
                        "batch_index": b.batch_index,
                        "stage": b.stage,
                        "targets": targets,
                    }
                )
        except Exception:
            logger.warning(
                f"[cf] Failed to collect publish batches for publish {publish_id}",
                exc_info=True,
            )
            return []
        return batches

    async def _fire_on_register(
        self,
        *,
        tenant: str,
        env: str,
        publish_record: Any,
        publish_type_str: str,
        batches: list[dict[str, Any]],
        operator: str,
    ) -> None:
        """Call ``on_register`` and persist the returned change_id (non-blocking).

        On success writes ``extra_config["cf"]["change_id"]`` /
        ``registered_at`` / ``terminal_reported=False`` / ``batches={}``.
        On failure (observer returns None or raises) the publish proceeds; no
        cf.change_id is persisted, so batch/terminal hooks skip themselves.
        """
        from secbaas.community.spi.changeflow import PublishCtx

        ctx = PublishCtx(
            publish_id=publish_record.id,
            tenant="alipay",
            env=publish_record.env,
            publish_type=publish_type_str,
            bot_id=publish_record.bot_id,
            bot_name=publish_record.name,
            instance_count=publish_record.replica_desired or 0,
            operator=publish_record.creator,
            last_publish_id=publish_record.last_publish_id,
            batches=batches,
        )
        change_id: str | None
        try:
            change_id = await self._cf_observer.on_register(ctx)
        except Exception:
            logger.warning(
                f"[cf] on_register raised for publish {publish_record.id}",
                exc_info=True,
            )
            return
        if not change_id:
            logger.warning(
                f"[cf] on_register returned no change_id for publish "
                f"{publish_record.id}; subsequent hooks will be skipped"
            )
            return
        # Persist cf sub-dict into extra_config (nested, not flattened).
        extra_config = dict(publish_record.extra_config or {})
        cf = extra_config.setdefault("cf", {})
        if not isinstance(cf, dict):
            cf = {}
            extra_config["cf"] = cf
        cf["change_id"] = change_id
        cf["registered_at"] = datetime.now().isoformat()
        cf["terminal_reported"] = False
        cf["batches"] = {}
        self._persist_observer_extra(
            tenant=tenant,
            env=env,
            publish_id=publish_record.id,
            extra_config=extra_config,
            modifier=operator,
        )

    def _fire_on_pre_check(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
        publish_record: Any,
        batch: Any,
    ) -> None:
        """Fire the ChangeFlow pre-check hook as a detached task (non-blocking).

        Reads ``cf.change_id``; if absent the call is skipped (register never
        happened). The task is created with ``asyncio.create_task`` so its
        outcome never blocks the batch. Construction errors are logged.
        """
        change_id = self._read_observer_change_id(publish_record.extra_config)
        if not change_id:
            return
        try:
            record_repo = self._publish_record_repo
            records = record_repo.list_by_publish_id_and_batch_id(
                publish_id, batch.id, tenant, env
            )
            targets = [
                (r.extra_config or {}).get("device_uuid")
                for r in records
                if (r.extra_config or {}).get("device_uuid")
            ]
            from secbaas.community.spi.changeflow import BatchCtx

            ctx = BatchCtx(
                publish_id=publish_id,
                change_id=change_id,
                stage=batch.stage,
                batch_index=batch.batch_index,
                targets=targets,
                bot_name=publish_record.name,
            )
            task = asyncio.create_task(self._run_pre_check_safe(ctx))
            _CF_PRE_CHECK_TASKS.add(task)
            task.add_done_callback(_CF_PRE_CHECK_TASKS.discard)
        except Exception:
            logger.warning(
                f"[cf] on_pre_check dispatch failed for publish {publish_id} "
                f"batch {batch.id}",
                exc_info=True,
            )

    async def _run_pre_check_safe(self, ctx: Any) -> None:
        """Run on_pre_check and swallow any observer failure."""
        try:
            await self._cf_observer.on_pre_check(ctx)
        except Exception:
            logger.warning(
                f"[cf] on_pre_check raised for publish {ctx.publish_id} "
                f"batch {ctx.batch_index}",
                exc_info=True,
            )

    async def _fire_on_batch_result(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
        batch: Any,
        batch_status: str,
        counts: dict[str, int],
    ) -> None:
        """Fire the ChangeFlow batch-result hook (observe-only, non-blocking).

        Reads ``cf.change_id``; if absent the call is skipped. Constructs
        BatchCtx with the per-device result states and the batch outcome, then
        awaits the observer inside a try/except so a failure never reaches the
        publish state machine.
        """
        try:
            publish_record = self._publish_repo.get_by_id(publish_id, tenant, env)
            if publish_record is None:
                return
            change_id = self._read_observer_change_id(publish_record.extra_config)
            if not change_id:
                return
            record_repo = self._publish_record_repo
            records = record_repo.list_by_publish_id_and_batch_id(
                publish_id, batch.id, tenant, env
            )
            device_states: list[dict[str, Any]] = []
            error_text: str | None = None
            for r in records:
                if r.result_status == PublishRecordResult.FAILED.value:
                    if error_text is None and r.result_message:
                        error_text = r.result_message
                device_states.append(
                    {
                        "device_uuid": (r.extra_config or {}).get("device_uuid"),
                        "state": r.result_status,
                    }
                )
            if error_text:
                error_text = error_text[:500]
            from secbaas.community.spi.changeflow import BatchCtx

            ctx = BatchCtx(
                publish_id=publish_id,
                change_id=change_id,
                stage=batch.stage,
                batch_index=batch.batch_index,
                targets=[d["device_uuid"] for d in device_states if d["device_uuid"]],
                bot_name=publish_record.name,
                outcome=batch_status,
                device_states=device_states,
                error=error_text,
                occurred_at=batch.gmt_complete,
            )
            await self._cf_observer.on_batch_result(ctx)
        except Exception:
            logger.warning(
                f"[cf] on_batch_result failed for publish {publish_id} "
                f"batch {batch.id}",
                exc_info=True,
            )

    def _owns_live_device_binding(self, bot_id: int, tenant: str, env: str) -> bool:
        """True when the generation still holds device ownership nothing else does.

        Device ownership is authoritative in ``baas_bot_device_rel`` (the
        restore-resolution precedent, #2648: live rel rows identify the record
        generation that actually served devices). A rel row is *ownership* only
        while it is the device's live binding; a rel whose device is already
        bound by another live generation is a stale duplicate left by a
        corruption shape and may be tombstoned together with the swept row.
        """
        for rel in self._rel_repo.list_by_bot_id(bot_id, tenant, env):
            binding = self._rel_repo.get_by_device_uuid(rel.device_uuid, tenant, env)
            if binding is not None and binding.bot_id == bot_id:
                return True
        return False

    # ====================================================================
    # STATE MACHINE AND APPROVAL METHODS
    # ====================================================================

    # Per D-02: Valid state transitions (current_status, action) -> new_status
    #
    # Transition Categories:
    # ┌─────────────────────┬────────────────────────────────────────────────────┐
    # │ Category            │ Description                                        │
    # ├─────────────────────┼────────────────────────────────────────────────────┤
    # │ Initial Approval    │ PENDING → ACTIVE (approve) or REJECTED (reject)    │
    # │ Stage Completion    │ ACTIVE → APPROVING (stage complete, gate pending)  │
    # │                     │ ACTIVE → SUCCESS (all stages complete)             │
    # │                     │ ACTIVE → FAILED (execution error)                  │
    # │ Gate Approval       │ APPROVING → ACTIVE (approve, resume)               │
    # │                     │ APPROVING → REJECTED (reject)                      │
    # │                     │ APPROVING → REVOKED (revoke)                       │
    # └─────────────────────┴────────────────────────────────────────────────────┘
    #
    # Methods that trigger transitions:
    # - approve_publish(): Triggers "approve" action (PENDING/APPROVING → ACTIVE)
    # - reject_publish(): Triggers "reject" action (PENDING/APPROVING → REJECTED)
    # - revoke_publish(): Triggers "revoke" action (APPROVING → REVOKED)
    # - _transition_on_stage_complete(): Triggers "stage_complete" or "all_complete"
    # - _mark_failed(): Triggers "fail" action (ACTIVE → FAILED)
    TRANSITIONS: dict[tuple[str, str], str] = {
        # Initial approval
        ("PENDING", "approve"): "ACTIVE",
        ("PENDING", "reject"): "REJECTED",
        # Stage execution completion
        ("ACTIVE", "stage_complete"): "APPROVING",
        ("ACTIVE", "all_complete"): "SUCCESS",
        ("ACTIVE", "fail"): "FAILED",
        # Stage gate approval
        ("APPROVING", "approve"): "ACTIVE",
        ("APPROVING", "reject"): "REJECTED",
        ("APPROVING", "revoke"): "REVOKED",
    }

    def _can_transition(self, current_status: str, action: str) -> bool:
        """Check if state transition is valid."""
        return (current_status, action) in self.TRANSITIONS

    def _get_next_status(self, current_status: str, action: str) -> str | None:
        """Get next status after transition."""
        return self.TRANSITIONS.get((current_status, action))

    async def create_publish(
        self,
        tenant: str,
        bot_id: int,
        publish_type: PublishType,
        operator: str,
        request_id: str,
        config: PublishConfig | None = None,
    ) -> PublishResponse:
        """
        Create new publish request with stage configuration.

        Flow:
        1. Validate bot exists and tenant matches (tenant isolation per D-01 pattern)
        2. Validate no concurrent active publish (SVC-PUB-15)
        3. Generate batch configuration for publish type (D-01a)
        4. Create baas_publish record with status=PENDING (awaiting approval)
        5. Create baas_publish_batch records for each stage
        6. Return publish response

        Args:
            tenant: Tenant name for isolation
            bot_id: Bot to publish
            publish_type: Type of publish (CREATE, UPDATE, RESTART, SCALE_UP, SCALE_DOWN)
            operator: User creating the publish
            request_id: Request ID for correlation (client-provided, required)
            config: Publish configuration (stages, bot_name, replica_desired, etc.)

        Returns:
            PublishResponse for created publish

        Raises:
            ValueError: If bot not found, tenant mismatch, or concurrent active publish
        """
        env = get_current_env()
        logger.info(
            f"[create_publish] tenant={tenant}, env={env}, bot={bot_id}, type={publish_type.value}, request_id={request_id}"
        )

        # Step 1: Validate bot exists and tenant matches
        bot = await self._bot_service.get_bot(
            tenant=tenant, bot_id=bot_id, include_status=False
        )
        if bot is None:
            logger.warning(
                f"Bot not found or tenant mismatch: bot={bot_id}, tenant={tenant}"
            )
            raise BotNotFoundError(str(bot_id))

        if publish_type == PublishType.UPDATE and config and config.template_uuid:
            # COSEC: Resolve the requested template within the current tenant before
            # persisting publish state, preventing cross-tenant template reuse.
            target_template = self._template_service.get_online_template_by_uuid(
                tenant=tenant,
                template_uuid=config.template_uuid,
            )
            if target_template is None:
                raise ValueError(
                    f"Template not found or not online: uuid={config.template_uuid}, "
                    f"tenant={tenant}"
                )

        lock_name = f"bot:publish:{tenant}:{env}:{bot.bot_uuid}"
        with self._lock_service.try_lock(
            lock_name, expire_seconds=_BOT_PUBLISH_LOCK_EXPIRE_SECONDS
        ) as lock:
            if not lock.acquired:
                raise PublishConflictError(
                    f"Cannot create {publish_type.value} publish for bot "
                    f"{bot.bot_uuid}: another publish is being created concurrently"
                )
            return await self._create_publish_locked(
                tenant=tenant,
                bot=bot,
                bot_id=bot_id,
                publish_type=publish_type,
                operator=operator,
                config=config,
                env=env,
            )

    async def _create_publish_locked(
        self,
        *,
        tenant: str,
        bot: Any,
        bot_id: int,
        publish_type: PublishType,
        operator: str,
        config: PublishConfig | None,
        env: str,
    ) -> PublishResponse:
        # Step 2: Check for concurrent active publish (SVC-PUB-15).
        # Generation-coverage per design D5.1: an UPDATE publish's bot_id is
        # its SOURCE bot row id, so a single-id lookup can miss a non-terminal
        # publish attached to another live generation of the same bot_uuid.
        # Resolve ALL live generation ids for the uuid, list the non-terminal
        # publishes pointing at any of them (id descending, newest first), and
        # route every returned active through the existing four-branch
        # classifier below unchanged. Orphan and stale resolutions fall
        # through to re-query; a different-type conflict raises and a
        # same-type repeat returns idempotently.
        publish_repo = self._publish_repo
        # Termination guard: each active publish is processed at most once, so the
        # loop cannot spin when a status write does not take effect; an
        # unresolved repeat later surfaces at the classifier's conflict or
        # idempotent branches.
        processed_active_ids: set[int] = set()
        # Set when a DESTROY is accepted while another publish is still in
        # flight: the new publish is created normally (batches and device
        # records included) but must not execute before that publish reaches a
        # terminal status. Persisted as extra_config["wait_for_publish_id"].
        queued_behind_publish_id: int | None = None
        while True:
            generation_ids = [
                r.id for r in self._bot_repo.list_by_bot_uuid(bot.bot_uuid, tenant, env)
            ]
            actives = [
                p
                for p in publish_repo.list_active_by_bot_ids(
                    generation_ids, tenant, env
                )
                if p.id not in processed_active_ids
            ]
            if not actives:
                break
            active_publish = actives[0]
            processed_active_ids.add(active_publish.id)
            # Check if active publish is an orphan (has no batch records),
            # which indicates the previous create_publish call was interrupted
            # after inserting baas_publish but before inserting baas_publish_batch.
            # Orphan publishes block new publishes forever since they never
            # transition out of PENDING. Auto-clean them so the new publish
            # can proceed.
            batch_repo = self._publish_batch_repo
            existing_batches = batch_repo.list_by_publish_id(
                active_publish.id, tenant, env
            )
            if not existing_batches:
                logger.warning(
                    f"Orphan publish detected: id={active_publish.id}, "
                    f"type={active_publish.publish_type}, status={active_publish.status}. "
                    f"Publish record exists but has no batch records — cleaning up "
                    f"and proceeding with new publish."
                )
                try:
                    if active_publish.publish_type == PublishType.UPDATE.value:
                        self._cleanup_pending_clone_on_update_failure(
                            tenant=tenant,
                            publish_id=active_publish.id,
                            operator=operator,
                        )
                    publish_repo.update_status(
                        publish_id=active_publish.id,
                        tenant=tenant,
                        env=env,
                        status=PublishStatus.FAILED.value,
                        modifier=operator,
                    )
                    logger.info(
                        f"Orphan publish {active_publish.id} cleaned up — "
                        f"marked as FAILED"
                    )
                    await self._fire_on_publish_terminal(
                        tenant=tenant,
                        env=env,
                        publish_id=active_publish.id,
                        status=PublishStatus.FAILED.value,
                        reason="orphan publish auto-cleaned",
                        operator=operator,
                        publish_record=active_publish,
                    )
                except Exception as cleanup_error:
                    logger.error(
                        f"Failed to auto-clean orphan publish {active_publish.id}: "
                        f"{cleanup_error}",
                        exc_info=True,
                    )
                    raise PublishConflictError(
                        f"Orphan publish exists for this bot "
                        f"(existing_id={active_publish.id}, "
                        f"status={active_publish.status}) but auto-cleanup failed. "
                        f"Manual cleanup required before creating new publish."
                    ) from cleanup_error
            else:
                # Check if the active publish is stale (exceeded timeout threshold).
                # If stale, resolve it to FAILED and allow the new publish to proceed
                # regardless of whether the publish type matches.
                time_since_modified = publish_repo.now() - active_publish.gmt_modified
                timeout_threshold = timedelta(
                    seconds=DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS
                )
                if time_since_modified > timeout_threshold:
                    logger.warning(
                        f"Stale publish detected: id={active_publish.id}, "
                        f"type={active_publish.publish_type}, "
                        f"status={active_publish.status}, "
                        f"gmt_modified={active_publish.gmt_modified}, "
                        f"stale_for={time_since_modified.total_seconds():.0f}s "
                        f"(threshold={DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS}s). "
                        f"Auto-resolving to FAILED to allow "
                        f"{publish_type.value} publish to proceed."
                    )
                    await self._resolve_stalled_publish(
                        active_publish,
                        tenant=tenant,
                        env=env,
                        operator=operator,
                        reason="stale publish auto-resolved",
                    )
                elif active_publish.publish_type != publish_type.value:
                    if publish_type == PublishType.DESTROY:
                        queued_behind_publish_id = self._queue_destroy_behind(
                            active_publish, time_since_modified
                        )
                        break
                    # Case A: Different publish type, not stale — conflict
                    logger.warning(
                        f"Concurrent publish type mismatch: "
                        f"existing_type={active_publish.publish_type}, "
                        f"requested_type={publish_type.value}, "
                        f"existing_id={active_publish.id}, "
                        f"age={time_since_modified.total_seconds():.0f}s "
                        f"(threshold={DEFAULT_PUBLISH_LEVEL_TIMEOUT_SECONDS}s)"
                    )
                    raise PublishConflictError(
                        f"Cannot create {publish_type.value} publish: "
                        f"bot has active {active_publish.publish_type} publish "
                        f"(id={active_publish.id})"
                    )
                else:
                    # Case B: Same publish type, not stale — idempotent return
                    logger.warning(
                        f"Concurrent publish found: "
                        f"existing_id={active_publish.id}, "
                        f"requested_type={publish_type.value}"
                    )
                    logger.info(
                        f"Returning existing publish {active_publish.id} "
                        f"instead of creating new one"
                    )
                    return self._build_publish_response(active_publish)

        # Reconcile sweep for unclaimed clones (design D5, strictly BEFORE the
        # Step 4 insert so the publish this call creates can never sweep its
        # own clone): the classifier above proved there is no non-terminal
        # publish for any LIVE generation, so a still-live PENDING row of the
        # uuid is garbage from a past terminal-path leak or the creation crash
        # window. The protection set (D5.6/D5.7) is computed independently
        # over ALL generations including retired/soft-deleted ones: a uuid
        # with ANY unfinished publish is in-flight, so every clone claimed by
        # one of those publishes stays untouched — an admin-retired source
        # mid-update must not lose its clone to this sweep. The resolved
        # source row is always protected too (a never-published first
        # generation PENDING row fronts this very CREATE publish). Device
        # safety: a generation that still owns live
        # ``baas_bot_device_rel`` rows is protected as well — sweeping it
        # would tombstone its rels and detach live devices. If a concurrent
        # competitor claimed a clone in the race window, the unique keys
        # arbitrate — never a delete.
        all_generations = self._bot_repo.list_by_bot_uuid_including_deleted(
            bot.bot_uuid, tenant, env
        )
        all_generation_ids = [r.id for r in all_generations]
        protected_bot_ids: set[int] = {bot_id}
        for active in publish_repo.list_active_by_bot_ids(
            all_generation_ids, tenant, env
        ):
            target_bot_id = (active.extra_config or {}).get("target_bot_id")
            if isinstance(target_bot_id, int):
                protected_bot_ids.add(target_bot_id)
        for generation_id in all_generation_ids:
            if self._owns_live_device_binding(generation_id, tenant, env):
                protected_bot_ids.add(generation_id)
        reconciled = self._bot_repo.reconcile_unclaimed_pending_bots(
            bot.bot_uuid,
            tenant,
            env,
            modifier=operator,
            exclude_bot_ids=protected_bot_ids,
        )
        if reconciled:
            logger.warning(
                f"Reconcile sweep reclaimed {reconciled} unclaimed PENDING clone(s) "
                f"for bot {bot.bot_uuid} before creating {publish_type.value} publish"
            )

        # Step 2.5: Infer device count and derive scale_amount
        # For non-CREATE types, we need the current device count:
        # - SCALE types: to derive scale_amount = |current - target|
        # - DESTROY/STOP: to size batches across ALL eligible devices
        # - Other types: to infer replica_desired for auto-compact
        is_scale_type = publish_type in (PublishType.SCALE_UP, PublishType.SCALE_DOWN)
        is_terminal_type = publish_type in (PublishType.DESTROY, PublishType.STOP)
        scale_amount: int | None = None
        target_device_count: int | None = None
        if is_terminal_type:
            # DESTROY/STOP carry no replica_desired and must cover every ACTIVE
            # device. Use the same eligibility rule as
            # _create_device_records_for_publish so the batch plan and the
            # device-record selection can never disagree on the target set.
            existing_devices = self._device_repo.list_by_bot_id(
                bot_id=bot.id, tenant=tenant, env=env
            )
            target_device_count = len(terminal_eligible_devices(existing_devices))
            logger.info(
                f"Resolved target_device_count={target_device_count} for "
                f"{publish_type.value}: bot_id={bot.id}"
            )
        needs_device_count = publish_type != PublishType.CREATE and (
            config is None or not config.replica_desired
        )
        if is_scale_type and config and config.replica_desired:
            # SCALE types: derive scale_amount from replica_desired and current count
            device_repo = self._device_repo
            existing_devices = device_repo.list_by_bot_id(
                bot_id=bot.id, tenant=tenant, env=env
            )
            active_device_count = len(
                [d for d in existing_devices if d.status != "RELEASED"]
            )
            scale_amount = abs(config.replica_desired - active_device_count)
            logger.info(
                f"Derived scale_amount={scale_amount} for "
                f"{publish_type.value}: target={config.replica_desired}, current={active_device_count}"
            )
            # Validate: scale_amount must be positive and direction must match type
            if scale_amount <= 0:
                raise ValueError(
                    f"Invalid scale operation: target={config.replica_desired}, "
                    f"current={active_device_count} — no devices to scale"
                )
            if (
                publish_type == PublishType.SCALE_UP
                and config.replica_desired <= active_device_count
            ):
                raise ValueError(
                    f"SCALE_UP requires target > current: target={config.replica_desired}, "
                    f"current={active_device_count}"
                )
            if (
                publish_type == PublishType.SCALE_DOWN
                and config.replica_desired >= active_device_count
            ):
                raise ValueError(
                    f"SCALE_DOWN requires target < current: target={config.replica_desired}, "
                    f"current={active_device_count}"
                )
        elif needs_device_count:
            from secbaas.community.api.device_manage import DeviceStatus

            if publish_type == PublishType.UPDATE:
                # For UPDATE, use the source bot record's replica_desired
                # (the bot config that was deployed, not the device count)
                replica_desired = bot.replica_desired
                if not replica_desired:
                    raise ValueError(
                        f"Bot {bot.id} has no replica_desired configured. "
                        f"UPDATE publish requires a valid replica_desired value."
                    )
                if config is None:
                    config = PublishConfig(replica_desired=replica_desired)
                else:
                    config.replica_desired = replica_desired
            elif publish_type == PublishType.RESTART:
                device_repo = self._device_repo
                existing_devices = device_repo.list_by_bot_id(
                    bot_id=bot.id, tenant=tenant, env=env
                )

                restart_scope = (
                    config.restart_scope if config else None
                ) or RestartScope.ALL

                include_updating = True
                # Generation-coverage per design D5.1: consult the same
                # uuid-scoped resolver as Step 2 (a live publish attached to
                # any generation of the uuid means an update may be touching
                # this bot's devices right now), not only the current row id.
                restart_generation_ids = [
                    r.id
                    for r in self._bot_repo.list_by_bot_uuid(bot.bot_uuid, tenant, env)
                ]
                restart_actives = publish_repo.list_active_by_bot_ids(
                    restart_generation_ids, tenant, env
                )
                if restart_actives:
                    logger.info(
                        f"[create_publish] RESTART bot_id={bot.id} has active publish "
                        f"{restart_actives[0].id}, excluding UPDATING devices"
                    )
                    include_updating = False

                if restart_scope == RestartScope.UNHEALTHY:
                    eligible = {
                        DeviceStatus.FAILED.value,
                        DeviceStatus.PENDING.value,
                        DeviceStatus.STOPPED.value,
                    }
                else:
                    eligible = {
                        DeviceStatus.ACTIVE.value,
                        DeviceStatus.FAILED.value,
                        DeviceStatus.PENDING.value,
                        DeviceStatus.STOPPED.value,
                    }
                if include_updating:
                    eligible.add(DeviceStatus.UPDATING.value)

                restart_device_count = len(
                    [d for d in existing_devices if d.status in eligible]
                )

                if restart_device_count == 0:
                    raise ValueError(
                        "No eligible devices found to restart"
                        f" (scope={restart_scope.value}, "
                        f"include_updating={include_updating})"
                    )

                if config is None:
                    config = PublishConfig(replica_desired=restart_device_count)
                else:
                    config.replica_desired = restart_device_count

        # Snapshot config after replica_desired inference (must be AFTER
        # the elif needs_device_count block so corrected values are captured)
        extra_config = config.model_dump(exclude_none=True) if config else {}
        self._mark_publish_queued(
            extra_config, queued_behind_publish_id, bot_id, publish_type
        )
        if publish_type in (PublishType.UPDATE, PublishType.UPDATE_DEVICE):
            from secbaas.community.core.service.bot_manage import merge_deploy_config

            # The direct publish API also needs request-scoped image semantics.
            # Persist an explicit null for a new update with no deployment config;
            # an absent key remains the compatibility signal for legacy publishes.
            deploy_config = merge_deploy_config(
                bot.config.deploy_config if bot.config else None,
                config.deploy_config if config else None,
            )
            extra_config["deploy_config"] = (
                deploy_config.model_dump(exclude_none=True)
                if deploy_config is not None
                else None
            )

        # Step 3: Generate batch configuration
        batch_configs = self._generate_batches(
            publish_type,
            config,
            scale_amount=scale_amount,
            target_device_count=target_device_count,
        )
        logger.info(f"Generated {len(batch_configs)} batches for {publish_type.value}")

        # Step 4: Create baas_publish record with status=PENDING
        merge_config = extra_config
        if "stages" not in merge_config:
            # Use defaults from PublishConfig
            defaults = PublishConfig.get_defaults_for_type(publish_type)
            merge_config = {**defaults, **merge_config}

        # Extract top-level fields from config to pass as separate columns
        replica_desired = merge_config.get("replica_desired")
        batch_capacity = merge_config.get("batch_capacity")
        batch_number = merge_config.get("batch_number")
        cooldown_seconds = merge_config.get("cooldown_seconds")
        config_version = merge_config.get("config_version")
        bot_name = merge_config.get("bot_name")

        publish_id = publish_repo.insert_publish(
            tenant=tenant,
            env=env,
            domain=bot.domain,
            bot_id=bot_id,
            publish_type=publish_type.value,
            status=PublishStatus.PENDING.value,
            extra_config=merge_config,
            creator=operator,
            modifier=operator,
            replica_desired=replica_desired,
            batch_capacity=batch_capacity,
            batch_number=batch_number,
            cooldown_seconds=cooldown_seconds,
            config_version=config_version,
            name=bot_name,
        )
        logger.info(f"Created publish record: id={publish_id}")

        # Step 4.5: For UPDATE publish, create new bot record with PENDING status
        if publish_type == PublishType.UPDATE:
            from secbaas.community.api.bot_manage import BotConfig as BotConfigModel

            new_bot_config = None
            if config and config.deploy_config:
                new_bot_config = BotConfigModel(
                    deploy_config=config.deploy_config,
                    callback_timeout_seconds=config.callback_timeout_seconds,
                    auto_approve_publish=config.auto_approve,
                )
            # Preserve the old clone's metadata when no deployment override was
            # supplied, but never let clone fallback restore its previous image.
            new_bot_extra_config = (
                new_bot_config.model_dump(exclude_none=True)
                if new_bot_config is not None
                else dict(bot.config.model_dump(exclude_none=True))
                if bot.config
                else {}
            )
            new_bot_extra_config["deploy_config"] = extra_config["deploy_config"]
            try:
                new_bot_id = self._bot_repo.try_insert_pending_bot(
                    source_bot_id=bot_id,
                    tenant=tenant,
                    env=env,
                    extra_config=new_bot_extra_config,
                    name=config.bot_name if config else None,
                    template_uuid=config.template_uuid if config else None,
                    modifier=operator,
                )
            except BotRecordConflictError as exc:
                raise PublishConflictError(
                    f"Cannot create {publish_type.value} publish for bot "
                    f"{bot.bot_uuid}: a PENDING update record already exists"
                ) from exc
            merge_config["target_bot_id"] = new_bot_id
            publish_repo.update_publish(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                extra_config=merge_config,
                modifier=operator,
            )
            logger.info(
                f"Created PENDING bot record for UPDATE publish: "
                f"target_bot_id={new_bot_id}, publish_id={publish_id}"
            )

        # Step 5: Create baas_publish_batch records
        batch_repo = self._publish_batch_repo
        batch_records: list[PublishBatchRecord] = []
        for batch_cfg in batch_configs:
            batch_id = batch_repo.insert_batch(
                tenant=tenant,
                env=env,
                domain=bot.domain,
                publish_id=publish_id,
                bot_id=bot_id,
                batch_index=batch_cfg.batch_index,
                batch_capacity=batch_cfg.batch_capacity,
                status=BatchStatus.PENDING.value,
                creator=operator,
                modifier=operator,
                extra_config=PublishBatchConfig(
                    stage=batch_cfg.stage,
                    cooldown_seconds=batch_cfg.cooldown_seconds,
                    device_count=batch_cfg.device_count,
                ).model_dump(),
            )
            batch_record = batch_repo.get_by_id(batch_id, tenant, env)
            if batch_record:
                batch_records.append(batch_record)
        logger.info(
            f"Created {len(batch_configs)} batch records for publish {publish_id}"
        )

        # Step 5.5: Pre-create device-level publish records (with PENDING status)
        self._create_device_records_for_publish(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            publish_type=publish_type,
            bot_record=bot,
            batch_records=batch_records,
            operator=operator,
            publish_config=config,
        )

        # Step 6: Return publish response
        publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        # ChangeFlow observe-only register hook (P1 W2).
        # Register an online Create/Update publish so ChangeFlow opens a change
        # to observe it. Fire-and-await (change_id is needed by later batch/
        # terminal hooks), but never block the publish on a failure: an observer
        # error leaves extra_config without a cf.change_id and the later hooks
        # skip themselves.
        try:
            publish_stage = (publish_record.extra_config or {}).get("publish_stage")
            trigger_source = (publish_record.extra_config or {}).get("trigger_source")
            if trigger_source == "bot_self_heal":
                logger.info(
                    "[cf] changeflow_skipped publish=%s trigger_source=%s",
                    publish_id, trigger_source,
                )
                logger.info(
                    "[notify] notification_skipped publish=%s trigger_source=%s reason=self_heal",
                    publish_id, trigger_source,
                )
            elif publish_stage == "online" and publish_type.value in (
                "CREATE",
                "UPDATE",
                "RESTART",
            ):
                # Build the frozen release plan (stages/batches/targets) from
                # the just-persisted batch + record rows so the observer sees the
                # real device mapping, not an empty placeholder.
                cf_batches = self._collect_publish_batches(
                    tenant=tenant, env=env, publish_id=publish_id
                )
                await self._fire_on_register(
                    tenant=tenant,
                    env=env,
                    publish_record=publish_record,
                    publish_type_str=publish_type.value,
                    batches=cf_batches,
                    operator=operator,
                )
        except Exception:
            logger.warning(
                f"[cf] on_register failed for publish {publish_id}",
                exc_info=True,
            )

        current_stage = self._get_current_stage(tenant, publish_id)
        return PublishResponse(
            id=publish_record.id,
            bot_id=publish_record.bot_id,
            publish_type=publish_record.publish_type,
            status=publish_record.status,
            stage=current_stage,
            extra_config=_extra_config_to_publish_config(publish_record.extra_config),
            creator=publish_record.creator,
            modifier=publish_record.modifier,
            gmt_create=publish_record.gmt_create,
            gmt_modified=publish_record.gmt_modified,
        )

    def _generate_batches(
        self,
        publish_type: PublishType,
        config: PublishConfig | None = None,
        scale_amount: int | None = None,
        target_device_count: int | None = None,
    ) -> list[BatchConfig]:
        """Generate batch configurations for publish type.

        Per D-01a: Type-specific pipeline generation.

        Pipeline Stage Map:
        ┌─────────────────┬──────────────────────────────────────────────────────────┐
        │ PublishType     │ Stages                                                    │
        ├─────────────────┼──────────────────────────────────────────────────────────┤
        │ CREATE          │ PREPUB → GRAY → PROD_FIRST_BATCH → PROD_OTHER_BATCH      │
        │ UPDATE          │ PREPUB → GRAY → PROD_FIRST_BATCH → PROD_OTHER_BATCH      │
        │ RESTART         │ PROD_FIRST_BATCH → PROD_OTHER_BATCH                      │
        │ SCALE_UP        │ direct (mapped to PROD_FIRST_BATCH)                      │
        │ SCALE_DOWN      │ direct (mapped to PROD_FIRST_BATCH)                      │
        │ DESTROY         │ direct (mapped to PROD_FIRST_BATCH)                      │
        └─────────────────┴──────────────────────────────────────────────────────────┘

        Auto-Compact Logic:
        When device_count <= stage_count, the pipeline is compacted to reduce stages:

        ┌────────────────┬─────────────────────────────────────────────────────────┐
        │ Device Count   │ Effective Stages                                        │
        ├────────────────┼─────────────────────────────────────────────────────────┤
        │ 1              │ PROD_FIRST_BATCH only (single stage)                    │
        │ 2              │ Last 2 stages from pipeline                             │
        │ 3              │ Last 3 stages from pipeline                             │
        │ 4+             │ Full 4-stage pipeline (for CREATE/UPDATE)               │
        ├────────────────┼─────────────────────────────────────────────────────────┤
        │ SCALE types    │ No auto-compact; uses batch_capacity chunking instead   │
        └────────────────┴─────────────────────────────────────────────────────────┘

        Device Distribution (when replica_desired is set):
        - Devices are evenly distributed across stages
        - First N stages get base_devices + 1 for remainder distribution
        - Each stage gets at least floor(device_count / stage_count) devices

        Batch Splitting:
        - Each stage can have multiple batches if device_count > batch_capacity
        - Example: 250 devices with batch_capacity=100 → 3 batches (100, 100, 50)

        Args:
            publish_type: Type of publish operation
            config: Optional publish configuration with stage overrides
            scale_amount: For SCALE types, the number of devices to add/remove
                         (auto-derived in create_publish from |target - current|)

        Returns:
            List of BatchConfig with batch_index, stage, batch_capacity, cooldown, device_count
        """
        batches: list[BatchConfig] = []
        batch_index = 0

        # Preserve original config's top-level fields
        original_replica_desired = config.replica_desired if config else None
        original_batch_capacity = config.batch_capacity if config else None

        # Use provided config or defaults for type
        if config is None or not config.stages:
            defaults = PublishConfig.get_defaults_for_type(publish_type)
            config = PublishConfig.model_validate(defaults)
            # Restore original top-level fields that may have been set by caller
            if original_replica_desired:
                config.replica_desired = original_replica_desired
            if original_batch_capacity:
                config.batch_capacity = original_batch_capacity

        # Per D-01a mapping
        if publish_type in (PublishType.CREATE, PublishType.UPDATE):
            # 4-stage pipeline: PREPUB, GRAY, PROD_FIRST_BATCH, PROD_OTHER_BATCH
            stages = [
                ("PREPUB", PublishStage.PREPUB.value),
                ("GRAY", PublishStage.GRAY.value),
                ("PROD_FIRST_BATCH", PublishStage.PROD_FIRST_BATCH.value),
                ("PROD_OTHER_BATCH", PublishStage.PROD_OTHER_BATCH.value),
            ]
        elif publish_type == PublishType.RESTART:
            # 2-stage pipeline: PROD_FIRST_BATCH, PROD_OTHER_BATCH
            stages = [
                ("PROD_FIRST_BATCH", PublishStage.PROD_FIRST_BATCH.value),
                ("PROD_OTHER_BATCH", PublishStage.PROD_OTHER_BATCH.value),
            ]
        elif publish_type in (
            PublishType.SCALE_UP,
            PublishType.SCALE_DOWN,
            PublishType.STOP,
            PublishType.UPDATE_DEVICE,
        ):
            # SCALE_UP, SCALE_DOWN, STOP, UPDATE_DEVICE: direct execution
            stages = [("direct", PublishStage.PROD_FIRST_BATCH.value)]
        else:
            # DESTROY: direct execution with multiple batches
            stages = [("direct", PublishStage.PROD_FIRST_BATCH.value)]

        # Calculate total device count for auto-compact
        total_device_count = self._calculate_total_devices(
            config,
            stages,
            scale_amount=scale_amount,
            target_device_count=target_device_count,
        )

        # Auto-compact: progressive stages based on device count
        # 1 device → 1 stage (PROD_FIRST_BATCH), 2 devices → 2 stages, etc.
        # When replica_desired is set, always distribute 1 device per stage
        # SCALE types: do NOT distribute devices per stage, use batch_capacity instead
        effective_stages = stages
        is_scale_type = publish_type in (PublishType.SCALE_UP, PublishType.SCALE_DOWN)
        distribute_devices = total_device_count is not None and not is_scale_type

        if total_device_count and total_device_count < len(stages):
            if total_device_count == 1:
                # Single device: use PROD_FIRST_BATCH specifically
                # fmt: off
                prod_first_batch_stage = next(
                    (
                        s
                        for s in stages
                        if s[1] == PublishStage.PROD_FIRST_BATCH.value
                    ),
                    stages[0],
                )
                # fmt: on
                effective_stages = [prod_first_batch_stage]
            else:
                # Multiple devices: use last N stages (most production-relevant)
                effective_stages = stages[-total_device_count:]

        # Distribute devices across stages when replica_desired is set
        # For distribute_devices: calculate per-stage device count
        if distribute_devices and total_device_count:
            stage_count = len(effective_stages)
            base_devices = total_device_count // stage_count
            extra_devices = total_device_count % stage_count
            # First 'extra_devices' stages get base_devices + 1, rest get base_devices
            per_stage_devices = [
                base_devices + 1 if i < extra_devices else base_devices
                for i in range(stage_count)
            ]
        else:
            per_stage_devices = None

        for stage_idx, (stage_key, stage_value) in enumerate(effective_stages):
            stage_cfg = config.stages.get(stage_key, StageConfig())

            if distribute_devices and per_stage_devices:
                # Use pre-calculated per-stage device count
                device_count = per_stage_devices[stage_idx]
            elif is_scale_type:
                # SCALE types use total_device_count directly from scale_amount
                device_count = total_device_count or 0
            else:
                # No replica count and not a scale op: act on a single device.
                device_count = 1

            # Skip batches with zero devices
            if device_count <= 0:
                continue

            # Prioritize config.batch_capacity (caller override) over stage defaults
            batch_capacity = config.batch_capacity or stage_cfg.batch_capacity or 100
            cooldown = stage_cfg.cooldown_seconds

            # All types support multiple batches per stage based on batch_capacity
            devices_remaining = device_count
            while devices_remaining > 0:
                current_batch_capacity = min(batch_capacity, devices_remaining)
                batches.append(
                    BatchConfig(
                        batch_index=batch_index,
                        stage=stage_value,
                        batch_capacity=current_batch_capacity,
                        cooldown_seconds=cooldown if not is_scale_type else 0,
                        device_count=current_batch_capacity,
                    )
                )
                batch_index += 1
                devices_remaining -= current_batch_capacity

        return batches

    def _calculate_total_devices(
        self,
        config: PublishConfig,
        stages: list[tuple[str, str]],
        scale_amount: int | None = None,
        target_device_count: int | None = None,
    ) -> int | None:
        """Calculate total device count for auto-compact decision.

        Priority:
        0. target_device_count parameter (terminal ops DESTROY/STOP) - the live
           eligible device count, which these ops must cover in full
        1. scale_amount parameter (for SCALE_UP/DOWN) - the delta to add/remove
        2. config.replica_desired (for CREATE/UPDATE)
        3. Default: 1 device

        Stage configs no longer carry a ``device_count``: it never influenced
        the pipeline (even distribution from ``replica_desired`` always won), so
        it was removed rather than left as misleading config. When
        ``replica_desired`` is unset the publish acts on a single device, which
        keeps auto-compact working for small bots.

        DESTROY and STOP carry no replica_desired: they must act on every
        ACTIVE device, so the caller passes the live count as
        target_device_count. Without it these ops would collapse to a single
        device and silently leave the rest running (see the DESTROY leak fixed
        alongside this parameter).
        """
        # Terminal ops (DESTROY/STOP) carry an explicit live device count
        if target_device_count is not None:
            return target_device_count

        # Check scale_amount first (used by SCALE_UP/DOWN) - the actual delta
        if scale_amount:
            return scale_amount

        # Check replica_desired (used by CREATE/UPDATE)
        if config.replica_desired:
            return config.replica_desired

        # Default: 1 device. Stage default device_counts are batch-size configs,
        # NOT actual device counts. Summing PREPUB=2 + GRAY=4 = 6 would cause
        # _generate_batches to create a full 4-stage pipeline instead of 1 batch.
        return 1

    def _create_device_records_for_publish(
        self,
        tenant: str,
        env: str,
        publish_id: int,
        publish_type: PublishType,
        bot_record: BotRecord,
        batch_records: list[PublishBatchRecord],
        operator: str,
        publish_config: PublishConfig | None = None,
    ) -> None:
        """Pre-create device-level PublishRecordRecord entries at create_publish time.

        For each batch, selects eligible devices and creates PENDING status records.
        This replaces the dynamic insert_record() calls previously done in each
        _execute_*_batch handler.

        Per-type device selection:
        - CREATE: existing PENDING devices for the bot
        - UPDATE: ACTIVE+FAILED+PENDING+STOPPED devices for the bot
        - RESTART: devices per scope (all/unhealthy)
        - SCALE_UP: new devices via DeviceService.create_device()
        - SCALE_DOWN: oldest ACTIVE devices
        - DESTROY: every non-RELEASED device (see terminal_eligible_devices)
        """
        from secbaas.community.api.device_manage import (
            DeviceConfig,
            DeviceCreate,
            DeviceStatus,
        )

        device_repo = self._device_repo
        record_repo = self._publish_record_repo
        domain = bot_record.domain
        bot_id = bot_record.id

        eligible_devices: list = []
        event_type: str = ""

        if publish_type == PublishType.CREATE:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            eligible_devices = [
                d for d in all_devices if d.status == DeviceStatus.PENDING.value
            ]
            event_type = PublishEventType.CREATE.value
            logger.info(
                f"[create_device_records] CREATE publish_id={publish_id} "
                f"found {len(eligible_devices)} PENDING devices"
            )

        elif publish_type == PublishType.UPDATE:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            eligible_devices = [
                d
                for d in all_devices
                if d.status
                in (
                    DeviceStatus.ACTIVE.value,
                    DeviceStatus.FAILED.value,
                    DeviceStatus.PENDING.value,
                    DeviceStatus.STOPPED.value,
                )
            ]
            event_type = PublishEventType.UPDATE.value
            logger.info(
                f"[create_device_records] UPDATE publish_id={publish_id} "
                f"found {len(eligible_devices)} ACTIVE+FAILED+PENDING+STOPPED devices"
            )

        elif publish_type == PublishType.RESTART:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )

            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
            restart_scope = RestartScope.ALL
            if publish_record and publish_record.extra_config:
                try:
                    scope_cfg = PublishConfig.model_validate(
                        publish_record.extra_config
                    )
                    restart_scope = scope_cfg.restart_scope or RestartScope.ALL
                except Exception:
                    pass

            if restart_scope == RestartScope.UNHEALTHY:
                eligible_statuses = {
                    DeviceStatus.FAILED.value,
                    DeviceStatus.STOPPED.value,
                    DeviceStatus.PENDING.value,
                }
            else:
                eligible_statuses = {
                    DeviceStatus.ACTIVE.value,
                    DeviceStatus.FAILED.value,
                    DeviceStatus.PENDING.value,
                    DeviceStatus.STOPPED.value,
                }
            eligible_devices = [d for d in all_devices if d.status in eligible_statuses]
            event_type = PublishEventType.RESTART.value
            logger.info(
                f"[create_device_records] RESTART publish_id={publish_id} "
                f"scope={restart_scope.value} found {len(eligible_devices)} devices"
            )

        elif publish_type == PublishType.SCALE_UP:
            if not bot_record.template_uuid:
                logger.error(
                    f"[create_device_records] Bot {bot_id} has no template_uuid "
                    f"for SCALE_UP publish_id={publish_id}"
                )
                return

            template = self._template_service.get_online_template_by_uuid(
                tenant, bot_record.template_uuid
            )
            if not template:
                logger.error(
                    f"[create_device_records] Template {bot_record.template_uuid} "
                    f"not found for SCALE_UP publish_id={publish_id}"
                )
                return

            bot_config = bot_record.config

            # Prefer deploy_config from this Scale Publish, then fall back
            # to Bot's persisted config, then to template defaults.
            effective_deploy_config = (
                publish_config.deploy_config
                if publish_config and publish_config.deploy_config
                else bot_config.deploy_config
                if bot_config
                else None
            )

            total_new_devices = sum(b.batch_capacity for b in batch_records)

            event_type = PublishEventType.CREATE.value
            logger.info(
                f"[create_device_records] SCALE_UP publish_id={publish_id} "
                f"creating {total_new_devices} new devices"
            )

            for i in range(total_new_devices):
                device_data = DeviceCreate(
                    domain=domain,
                    operator=operator,
                    extra_config=DeviceConfig(
                        template_uuid=bot_record.template_uuid,
                        deploy_config=effective_deploy_config,
                    ),
                )
                device = self._device_service.create_device(
                    tenant=tenant, data=device_data
                )
                rel_repo = self._rel_repo
                rel_repo.insert_rel(
                    bot_id=bot_id,
                    device_uuid=device.device_uuid,
                    tenant=tenant,
                    env=env,
                    domain=domain,
                    creator=operator,
                    modifier=operator,
                )
                eligible_devices.append(device)

        elif publish_type == PublishType.SCALE_DOWN:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            eligible_devices = sorted(
                [d for d in all_devices if d.status == DeviceStatus.ACTIVE.value],
                key=lambda d: d.id,
            )

            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
            target_uuids: list[str] = []
            if publish_record and publish_record.extra_config:
                try:
                    cfg = PublishConfig.model_validate(publish_record.extra_config)
                    target_uuids = cfg.target_device_uuids or []
                except Exception:
                    logger.warning(
                        f"[create_device_records] Failed to parse "
                        f"target_device_uuids for SCALE_DOWN "
                        f"publish_id={publish_id}"
                    )

            if target_uuids:
                target_set = set(target_uuids)
                present_uuids = {d.device_uuid for d in eligible_devices}
                missing = target_set - present_uuids
                if missing:
                    raise ValueError(
                        f"Requested SCALE_DOWN devices not ACTIVE/owned: "
                        f"{sorted(missing)}"
                    )
                eligible_devices = [
                    d for d in eligible_devices if d.device_uuid in target_set
                ]
                expected_scale_amount = sum(b.batch_capacity for b in batch_records)
                if len(eligible_devices) != expected_scale_amount:
                    raise ValueError(
                        f"SCALE_DOWN target_device_uuids count "
                        f"({len(eligible_devices)}) != scale_amount "
                        f"({expected_scale_amount})"
                    )

            event_type = PublishEventType.DESTROY.value
            logger.info(
                f"[create_device_records] SCALE_DOWN publish_id={publish_id} "
                f"found {len(eligible_devices)} ACTIVE devices"
                + (f" targeted={target_uuids}" if target_uuids else "")
            )

        elif publish_type == PublishType.DESTROY:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            eligible_devices = terminal_eligible_devices(all_devices)
            event_type = PublishEventType.DESTROY.value
            logger.info(
                f"[create_device_records] DESTROY publish_id={publish_id} "
                f"found {len(eligible_devices)} non-RELEASED devices"
                f" out of {len(all_devices)}"
            )

        elif publish_type == PublishType.STOP:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            eligible_devices = terminal_eligible_devices(all_devices)
            event_type = PublishEventType.STOP.value
            logger.info(
                f"[create_device_records] STOP publish_id={publish_id} "
                f"found {len(eligible_devices)} non-RELEASED devices"
                f" out of {len(all_devices)}"
            )

        elif publish_type == PublishType.UPDATE_DEVICE:
            all_devices = device_repo.list_by_bot_id(
                bot_id=bot_id, tenant=tenant, env=env
            )
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
            target_uuids = []
            if publish_record and publish_record.extra_config:
                try:
                    cfg = PublishConfig.model_validate(publish_record.extra_config)
                    target_uuids = cfg.target_device_uuids or []
                except Exception:
                    logger.warning(
                        f"[create_device_records] Failed to parse "
                        f"target_device_uuids for UPDATE_DEVICE publish_id={publish_id}"
                    )
            # Filter by target UUIDs and eligible statuses
            eligible_statuses = {
                DeviceStatus.ACTIVE.value,
                DeviceStatus.FAILED.value,
                DeviceStatus.PENDING.value,
                DeviceStatus.STOPPED.value,
            }
            device_map = {d.device_uuid: d for d in all_devices}
            eligible_devices = [
                device_map[uuid]
                for uuid in target_uuids
                if uuid in device_map and device_map[uuid].status in eligible_statuses
            ]
            event_type = PublishEventType.UPDATE_DEVICE.value
            logger.info(
                f"[create_device_records] UPDATE_DEVICE publish_id={publish_id} "
                f"targeted {len(target_uuids)} devices, "
                f"found {len(eligible_devices)} eligible"
            )

        if not eligible_devices:
            # DESTROY tolerates an empty teardown set when every device is
            # RELEASED: the bot has nothing left to tear down, so the publish
            # proceeds as an idempotent no-op instead of being rejected. This
            # is the only way DESTROY reaches an empty set under the broadened
            # terminal_eligible_devices rule, and keeping the check explicit
            # means a future widening of the eligible set cannot silently turn
            # into an unconditional no-op.
            #
            # STOP is deliberately excluded: a STOP with no teardown target
            # must keep surfacing as an error so a bot is never silently
            # "stopped" while residue has not actually been dealt with.
            if publish_type == PublishType.DESTROY and all(
                device.status == DeviceStatus.RELEASED.value for device in all_devices
            ):
                logger.info(
                    f"[create_device_records] DESTROY publish_id={publish_id} "
                    f"has {len(all_devices)} devices, all RELEASED; "
                    "allowing an idempotent no-op"
                )
                return

            logger.warning(
                f"[create_device_records] No eligible devices for "
                f"publish_id={publish_id} type={publish_type.value}"
            )
            raise ValueError(
                f"No eligible devices for {publish_type.value} publish "
                f"(publish_id={publish_id}): cannot create device-level records"
            )

        sorted_batches = sorted(batch_records, key=lambda b: b.batch_index)
        sorted_devices = sorted(eligible_devices, key=lambda d: d.id)

        device_idx = 0
        covered_device_count = 0
        for batch in sorted_batches:
            batch_cap = batch.batch_capacity
            batch_devices = sorted_devices[device_idx : device_idx + batch_cap]
            device_idx += batch_cap
            covered_device_count += len(batch_devices)

            for device in batch_devices:
                # Creation-time document keeps its original shape: the manual
                # retry / cleanup markers are added later, only when used.
                extra_config_dict = {
                    "device_uuid": device.device_uuid,
                    "provider_device_id": device.provider_device_id,
                    "publish_max_retry_times": (
                        publish_config.publish_max_retry_times
                        if publish_config is not None
                        else 0
                    ),
                    "publish_retry_count": 0,
                    "attempt_started_at": None,
                }
                extra_config = (
                    extra_config_dict
                    if extra_config_dict.get("device_uuid") is not None
                    or extra_config_dict.get("provider_device_id") is not None
                    else None
                )
                record_repo.insert_record(
                    tenant=tenant,
                    env=env,
                    domain=domain,
                    device_id=device.id,
                    bot_id=bot_id,
                    publish_id=publish_id,
                    batch_id=batch.id,
                    event_type=event_type,
                    result_status=PublishRecordResult.PENDING.value,
                    result_message=None,
                    creator=operator,
                    modifier=operator,
                    extra_config=extra_config,
                )

        logger.info(
            f"[create_device_records] publish_id={publish_id} type={publish_type.value} "
            f"created {covered_device_count} PENDING records "
            f"across {len(batch_records)} batches"
        )

        # The batch plan must cover the whole eligible set. A short plan used to
        # go unnoticed: DESTROY/STOP collapsed to one device and the remaining
        # devices were sliced away here, leaving ACTIVE sandboxes behind a
        # soft-deleted bot. Fail loudly instead of silently dropping devices.
        #
        # Only under-coverage is an error. Over-capacity is legitimate: a
        # provision batch may be sized larger than the devices it will create
        # or restart (e.g. CREATE with batch_capacity=5 and one pending device).
        # SCALE_DOWN is also exempt: it is *supposed* to cover a subset, keeping
        # the remainder running.
        covers_all_devices = publish_type not in (
            PublishType.SCALE_DOWN,
            PublishType.UPDATE_DEVICE,
            PublishType.RESTART,
        )
        if covers_all_devices and covered_device_count < len(sorted_devices):
            raise ValueError(
                f"Batch plan for {publish_type.value} publish "
                f"(publish_id={publish_id}) covers {covered_device_count} of "
                f"{len(sorted_devices)} eligible devices: refusing to drop "
                f"{len(sorted_devices) - covered_device_count} device(s)"
            )

    def _get_current_stage(self, tenant: str, publish_id: int) -> str | None:
        """Get current pipeline stage from the first non-completed batch.

        Returns the stage of the first batch that hasn't completed.
        Returns None if all batches are complete or no batches exist.
        """
        env = get_current_env()
        batch_repo = self._publish_batch_repo
        batches = batch_repo.list_by_publish_id(publish_id, tenant, env)

        if not batches:
            return None

        # Find first non-COMPLETED batch
        for batch in batches:
            if batch.status != BatchStatus.COMPLETED.value:
                return batch.stage

        # All batches complete
        return PublishStage.SUCCESS.value

    def _get_pending_batches(
        self, tenant: str, publish_id: int
    ) -> tuple[str | None, list[PublishBatchRecord]]:
        """Get pending batches (first non-COMPLETED stage) in ONE query.

        Returns (current_stage, batches) tuple.
        This avoids the circular dependency of querying batches twice.
        """
        env = get_current_env()
        batch_repo = self._publish_batch_repo
        all_batches = batch_repo.list_by_publish_id(publish_id, tenant, env)

        if not all_batches:
            return None, []

        # Find first non-COMPLETED batch to determine current stage
        pending_stage = None
        for batch in all_batches:
            if batch.status != BatchStatus.COMPLETED.value:
                pending_stage = batch.stage
                break

        if pending_stage is None:
            # All complete
            return PublishStage.SUCCESS.value, []

        # Filter batches by the pending stage
        pending_batches = [b for b in all_batches if b.stage == pending_stage]
        return pending_stage, pending_batches

    def _check_all_batches_complete(self, tenant: str, publish_id: int) -> bool:
        """Check if all batches for a publish are processed (no PENDING or RUNNING).

        Returns True if no batches are PENDING or RUNNING, meaning all stages complete.
        Returns False if there are still batches to process.
        """
        env = get_current_env()
        batch_repo = self._publish_batch_repo
        batches = batch_repo.list_by_publish_id(publish_id, tenant, env)

        if not batches:
            return False

        # Check if any batch is still pending or running
        for batch in batches:
            if batch.status in (BatchStatus.PENDING.value, BatchStatus.RUNNING.value):
                return False

        return True

    def _should_auto_complete(
        self, tenant: str, publish_id: int, config: PublishConfig
    ) -> bool:
        """Check if publish should auto-complete.

        Returns True if:
        - auto_complete config is True
        - All batches are COMPLETED (no PENDING, RUNNING, or FAILED)
        """
        if not config.auto_complete:
            return False

        env = get_current_env()
        batch_repo = self._publish_batch_repo
        batches = batch_repo.list_by_publish_id(publish_id, tenant, env)

        if not batches:
            return False

        # Auto-complete only when ALL batches are COMPLETED
        # - PENDING/RUNNING means there are more stages to execute
        # - FAILED means something went wrong, need manual intervention
        for batch in batches:
            if batch.status != BatchStatus.COMPLETED.value:
                return False

        return True

    def _get_publish_and_bot_record(
        self, tenant: str, publish_id: int
    ) -> tuple[PublishRecord | None, BotRecord | None]:
        """Get publish record and bot by ID with tenant verification.

        Returns (record, bot) tuple. Returns (None, None) if not found
        or tenant mismatch. The bot read is always needed for tenant
        verification, so we return it to avoid callers re-fetching it.

        For DESTROY publishes, the bot may have been soft-deleted after
        completion. In that case, we still need to find it for tenant
        verification — a soft-deleted bot matching tenant+env is still
        a valid ownership proof.
        """
        env = get_current_env()
        repo = self._publish_repo
        publish_record = repo.get_by_id(publish_id, tenant=tenant, env=env)

        if publish_record is None:
            return None, None

        bot_repo = self._bot_repo
        bot_record = bot_repo.get_by_id_including_deleted(
            publish_record.bot_id, tenant=tenant, env=env
        )
        if bot_record is None:
            logger.warning(
                f"Tenant mismatch for publish: tenant={tenant}, publish={publish_id}"
            )
            return None, None

        return publish_record, bot_record

    async def get_publish_bot_uuid(self, *, tenant: str, publish_id: int) -> str:
        """Resolve publish_id to bot_uuid with tenant verification.

        Two-hop lookup: publish_id -> PublishRecord -> BotRecord.bot_uuid.
        Uses get_by_id_including_deleted for the bot lookup to handle DESTROY
        publishes where the bot may have been soft-deleted.

        Raises PublishNotFoundError if the publish does not exist, the tenant
        does not match, or the associated bot record cannot be found.
        """
        env = get_current_env()
        publish_record = self._publish_repo.get_by_id(
            publish_id, tenant=tenant, env=env
        )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        bot_record = self._bot_repo.get_by_id_including_deleted(
            publish_record.bot_id, tenant=tenant, env=env
        )
        if bot_record is None:
            raise PublishNotFoundError(publish_id)

        return bot_record.bot_uuid

    def _build_publish_response(self, publish_record: PublishRecord) -> PublishResponse:
        """Build PublishResponse from a publish record without fetching bot_record.

        Use this when the caller already has publish_record and only needs the
        response — avoids the extra DB query to fetch bot_record for tenant
        verification (which was already done earlier in the call chain).
        """
        current_stage = self._get_current_stage(
            publish_record.tenant, publish_record.id
        )
        return PublishResponse(
            id=publish_record.id,
            bot_id=publish_record.bot_id,
            publish_type=publish_record.publish_type,
            status=publish_record.status,
            stage=current_stage,
            extra_config=_extra_config_to_publish_config(publish_record.extra_config),
            creator=publish_record.creator,
            modifier=publish_record.modifier,
            gmt_create=publish_record.gmt_create,
            gmt_modified=publish_record.gmt_modified,
        )

    async def _refresh_publish_response(
        self, tenant: str, publish_id: int
    ) -> PublishResponse:
        """Re-read publish record and build response (skips bot fetch).

        Use after status updates where the publish record needs a fresh read
        but bot_record was already verified earlier in the call chain.
        Saves 1 DB query vs calling get_publish() which also fetches bot_record.
        """
        env = get_current_env()
        repo = self._publish_repo
        publish_record = repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)
        return self._build_publish_response(publish_record)

    async def get_publish(self, tenant: str, publish_id: int) -> PublishResponse | None:
        """Get publish by ID with tenant verification (full, for API responses)."""
        env = get_current_env()
        logger.info(
            f"[get_publish] tenant={tenant}, env={env}, publish_id={publish_id}"
        )

        publish_record, bot_record = self._get_publish_and_bot_record(
            tenant, publish_id
        )
        if publish_record is None:
            return None

        current_stage = self._get_current_stage(tenant, publish_id)
        return PublishResponse(
            id=publish_record.id,
            bot_id=publish_record.bot_id,
            publish_type=publish_record.publish_type,
            status=publish_record.status,
            stage=current_stage,
            extra_config=_extra_config_to_publish_config(publish_record.extra_config),
            creator=publish_record.creator,
            modifier=publish_record.modifier,
            gmt_create=publish_record.gmt_create,
            gmt_modified=publish_record.gmt_modified,
        )

    async def approve_stage(
        self,
        tenant: str,
        publish_id: int,
        operator: str,
        comment: str | None = None,
        _called_internally: bool = False,
    ) -> PublishResponse:
        """
        Approve current stage and proceed.

        Per D-02: Handles both initial approval (PENDING -> ACTIVE) and
        stage-gate approval (APPROVING -> ACTIVE).

        Per D-10: Approver can also revoke after approval.

        Auto-execute: When transitioning from PENDING to ACTIVE, automatically
        executes all stages until completion or approval gate.

        Args:
            tenant: Tenant name for isolation
            publish_id: Publish to approve
            operator: User ID of operator
            comment: Optional approval comment
            _called_internally: Internal flag — when True, bypasses
                the auto_approve guard. Set by _auto_approve_publish loop.
        """
        env = get_current_env()
        logger.info(
            f"[approve_stage] publish_id={publish_id}, operator={operator}, "
            f"comment={comment}"
        )

        # Get publish and verify (lightweight — no bot status calc needed)
        publish_record, bot_record = self._get_publish_and_bot_record(
            tenant, publish_id
        )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        # Guard: ignore manual /approve calls when auto_approve is active
        extra_config = publish_record.extra_config or {}
        if extra_config.get("auto_approve") and not _called_internally:
            logger.info(
                f"[approve_stage] publish_id={publish_id} auto_approve is active, "
                f"ignoring manual approve call"
            )
            return await self._refresh_publish_response(tenant, publish_id)

        blocked = await self._hold_queued_publish(
            publish_record, tenant, env, "approve_stage"
        )
        if blocked is not None:
            return blocked

        current_status = publish_record.status

        if current_status == PublishStatus.SUCCESS.value:
            logger.info(
                f"[approve_stage] publish_id={publish_id} already SUCCESS, no-op"
            )
            return await self._refresh_publish_response(tenant, publish_id)

        if current_status == PublishStatus.ACTIVE.value:
            logger.info(
                f"[approve_stage] publish_id={publish_id} already ACTIVE, "
                f"continuing execution"
            )
            await self._auto_execute_stages(tenant, publish_id, operator)
            return await self._refresh_publish_response(tenant, publish_id)

        if current_status == PublishStatus.APPROVING.value:
            logger.info(
                f"[approve_stage] publish_id={publish_id} APPROVING, "
                f"transitioning to ACTIVE and continuing execution"
            )
            new_status = self._get_next_status(current_status, "approve")
            if new_status is None:
                raise ValueError(
                    f"No valid transition from {current_status} with action 'approve'"
                )
            repo = self._publish_repo
            repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=new_status,
                modifier=operator,
            )
            logger.info(
                f"Publish {publish_id} approved by {operator}, new status: {new_status}"
            )
            await self._auto_execute_stages(tenant, publish_id, operator)
            return await self._refresh_publish_response(tenant, publish_id)

        # Validate state transition
        if not self._can_transition(current_status, "approve"):
            raise ValueError(
                f"Cannot approve publish in status '{current_status}'. "
                f"Expected status: PENDING or APPROVING"
            )

        # Update status
        new_status = self._get_next_status(current_status, "approve")
        if new_status is None:
            raise ValueError(
                f"No valid transition from {publish_record.status} with action 'approve'"
            )
        repo = self._publish_repo
        repo.update_status(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            status=new_status,
            modifier=operator,
        )

        logger.info(
            f"Publish {publish_id} approved by {operator}, new status: {new_status}"
        )

        # Auto-execute when transitioning to ACTIVE (both PENDING→ACTIVE and APPROVING→ACTIVE)
        if new_status == PublishStatus.ACTIVE.value:
            logger.info(
                f"[approve_stage] Auto-executing stage for publish {publish_id}"
            )
            await self._auto_execute_stages(tenant, publish_id, operator)

        return await self._refresh_publish_response(tenant, publish_id)

    async def _auto_execute_stages(
        self, tenant: str, publish_id: int, operator: str
    ) -> None:
        """Dispatch current stage's batches and return.

        With async start hooks, execute_stage() returns immediately after
        dispatching devices. Subsequent stage execution is triggered by the
        callback handler when the current stage completes.
        For fully synchronous batches (DESTROY, SCALE_DOWN, all no-hook),
        execute_stage() handles stage advancement inline.
        """
        publish_record, bot_record = self._get_publish_and_bot_record(
            tenant, publish_id
        )

        if (
            publish_record is None
            or publish_record.status != PublishStatus.ACTIVE.value
        ):
            return

        # Check if there are pending batches
        current_stage, batches = self._get_pending_batches(tenant, publish_id)
        if not batches:
            return

        # Execute current stage (pass pre-fetched data to avoid redundant DB queries)
        try:
            await self.execute_stage(
                tenant,
                publish_id,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
                current_stage=current_stage,
                batches=batches,
            )
        except Exception as e:
            logger.error(
                f"Auto-execute failed for publish {publish_id}: {e}",
                exc_info=True,
            )

    async def reject_publish(
        self, tenant: str, publish_id: int, operator: str, reason: str
    ) -> PublishResponse:
        """
        Reject publish at any approval gate.

        Per D-02, D-10: Can reject from PENDING or APPROVING status.
        Marks publish as REJECTED - no further progress allowed.

        Note: For DESTROY publishes, the bot remains in DESTROYING status.
        The publish can be re-approved to continue the destruction.
        Bot status restoration is intentionally NOT performed since DESTROY
        is a terminal operation that should eventually complete.
        """
        env = get_current_env()
        logger.info(
            f"[reject_publish] publish_id={publish_id}, operator={operator}, "
            f"reason={reason}"
        )

        # Get publish and verify
        publish_record, bot_record = self._get_publish_and_bot_record(
            tenant, publish_id
        )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        # Validate state transition (can reject from PENDING or APPROVING)
        if publish_record.status not in ("PENDING", "APPROVING"):
            raise ValueError(
                f"Cannot reject publish in status '{publish_record.status}'. "
                f"Expected status: PENDING or APPROVING"
            )

        # Abandon the still-PENDING clone before the terminal REJECTED write
        # (design D2): a cleanup failure propagates and leaves the publish
        # non-terminal — the clone must never hide behind a terminal status.
        if publish_record.publish_type == PublishType.UPDATE.value:
            self._cleanup_pending_clone_on_update_failure(
                tenant=tenant,
                publish_id=publish_id,
                operator=operator,
            )

        # Update status to REJECTED
        repo = self._publish_repo
        repo.update_status(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            status="REJECTED",
            modifier=operator,
        )

        logger.info(f"Publish {publish_id} rejected by {operator}: {reason}")

        await self._fire_on_publish_terminal(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            status=PublishStatus.REJECTED.value,
            reason=reason,
            operator=operator,
            publish_record=publish_record,
        )
        # A DESTROY queued behind this publish can proceed now.
        await self._dispatch_publishes_waiting_on(tenant, env, publish_id, operator)

        return await self._refresh_publish_response(tenant, publish_id)

    async def revoke_publish(
        self, tenant: str, publish_id: int, operator: str, reason: str | None = None
    ) -> PublishResponse:
        """
        Revoke publish after approval but before next stage begins.

        Per D-10: Can only revoke from APPROVING status (after approval received,
        before execution resumes). Marks publish as REVOKED.

        Note: For DESTROY publishes, the bot remains in DESTROYING status.
        The publish can be re-approved to continue the destruction.
        Bot status restoration is intentionally NOT performed since DESTROY
        is a terminal operation that should eventually complete.
        """
        env = get_current_env()
        logger.info(
            f"[revoke_publish] publish_id={publish_id}, operator={operator}, "
            f"reason={reason}"
        )

        # Get publish and verify
        publish_record, bot_record = self._get_publish_and_bot_record(
            tenant, publish_id
        )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        # Validate state transition (can only revoke from APPROVING)
        if publish_record.status != "APPROVING":
            raise ValueError(
                f"Cannot revoke publish in status '{publish_record.status}'. "
                f"Expected status: APPROVING"
            )

        # Abandon the still-PENDING clone before the terminal REVOKED write
        # (design D2): a cleanup failure propagates and leaves the publish
        # non-terminal — the clone must never hide behind a terminal status.
        if publish_record.publish_type == PublishType.UPDATE.value:
            self._cleanup_pending_clone_on_update_failure(
                tenant=tenant,
                publish_id=publish_id,
                operator=operator,
            )

        # Update status to REVOKED
        repo = self._publish_repo
        repo.update_status(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            status="REVOKED",
            modifier=operator,
        )

        logger.info(f"Publish {publish_id} revoked by {operator}: {reason}")

        await self._fire_on_publish_terminal(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            status=PublishStatus.REVOKED.value,
            reason=reason,
            operator=operator,
            publish_record=publish_record,
        )
        # A DESTROY queued behind this publish can proceed now.
        await self._dispatch_publishes_waiting_on(tenant, env, publish_id, operator)

        return await self._refresh_publish_response(tenant, publish_id)

    def _assert_device_retryable(
        self,
        *,
        tenant: str,
        env: str,
        publish_id: int,
        device_uuid: str,
        max_manual_retries: int,
    ) -> object:
        """Validate every precondition for an operator-authorized device retry.

        Returns the target publish record. Raises ValueError prefixed with a
        stable error code that the HTTP layer maps to a status.
        """
        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            raise ValueError(f"PUBLISH_NOT_FOUND: publish_id={publish_id}")
        if publish.status in (
            PublishStatus.SUCCESS.value,
            PublishStatus.REVOKED.value,
            PublishStatus.REJECTED.value,
        ):
            raise ValueError(
                f"PUBLISH_TERMINAL: publish_id={publish_id} is {publish.status}"
            )

        device = self._device_repo.get_by_device_uuid(
            device_uuid=device_uuid, tenant=tenant, env=env, status=None
        )
        if device is None:
            raise ValueError(f"DEVICE_NOT_IN_PUBLISH: device_uuid={device_uuid}")

        record = self._publish_record_repo.get_by_device_id_and_publish_id(
            device.id, publish_id, tenant, env
        )
        if record is None:
            raise ValueError(
                f"DEVICE_NOT_IN_PUBLISH: device_uuid={device_uuid} "
                f"has no record in publish_id={publish_id}"
            )
        if record.result_status != PublishRecordResult.FAILED.value:
            raise ValueError(
                f"RECORD_NOT_FAILED: record_id={record.id} is {record.result_status}"
            )

        state = self._publish_record_repo.get_retry_state(record.id, tenant, env)
        if state is not None and not self._provider_supports_retry(record, tenant, env):
            raise ValueError(
                f"PROVIDER_RETRY_UNSUPPORTED: device_uuid={device_uuid} "
                f"provider is not retryable"
            )
        if state is not None and state.publish_manual_retry_count >= max_manual_retries:
            raise ValueError(
                f"MANUAL_RETRY_EXHAUSTED: record_id={record.id} already retried "
                f"{state.publish_manual_retry_count} times "
                f"(limit={max_manual_retries})"
            )
        return record

    async def retry_device(
        self,
        *,
        tenant: str,
        publish_id: int,
        device_uuid: str,
        operator: str,
        max_manual_retries: int = 3,
    ) -> dict:
        """Retry one failed device inside an existing publish.

        Unlike :meth:`retry_publish`, which rebuilds the whole publish, this
        re-provisions a single device through the same per-device orchestrator
        the automatic retry path uses. Once the device reports success, the
        publish may be reconciled back to its pre-failure status (see
        ``_reconcile_failed_stage``).

        Raises ValueError for every precondition violation; the HTTP layer maps
        the message prefix to a status code.
        """
        env = get_current_env()
        if max_manual_retries is None or max_manual_retries < 1:
            max_manual_retries = DEFAULT_MAX_MANUAL_RETRIES

        logger.info(
            f"[retry_device] publish_id={publish_id}, device_uuid={device_uuid}, "
            f"operator={operator}, max_manual_retries={max_manual_retries}"
        )

        record = self._assert_device_retryable(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            device_uuid=device_uuid,
            max_manual_retries=max_manual_retries,
        )

        if not await self._reopen_failed_update(
            tenant=tenant, publish_id=publish_id, operator=operator
        ):
            raise ValueError(
                f"UPDATE_RETRY_BLOCKED: publish_id={publish_id} cannot be "
                f"reopened (clone slot taken by a competing generation)"
            )

        started = await self._drive_record_attempt(
            record=record,
            tenant=tenant,
            operator=operator,
            publish_id=publish_id,
            failure_reason="Operator-authorized device retry",
            manual=True,
            max_manual_retries=max_manual_retries,
        )
        if not started:
            raise ValueError(
                f"MANUAL_RETRY_EXHAUSTED: record_id={record.id} could not be "
                f"retried (retry budget exhausted or attempt already claimed)"
            )

        refreshed = self._publish_record_repo.get_retry_state(record.id, tenant, env)
        return {
            "publish_id": publish_id,
            "device_uuid": device_uuid,
            "record_id": record.id,
            "result_status": PublishRecordResult.PROCESSING.value,
            "publish_manual_retry_count": getattr(
                refreshed, "publish_manual_retry_count", 0
            ),
            "max_manual_retries": max_manual_retries,
        }

    async def retry_failed_devices(
        self,
        *,
        tenant: str,
        publish_id: int,
        operator: str,
        max_manual_retries: int = 3,
    ) -> dict:
        """Retry every failed device of a publish in one call.

        Delegates to :meth:`retry_device` per device so the single-device and
        bulk paths cannot diverge. A failure on one device never aborts the
        rest: each outcome is reported individually so the operator can see
        exactly which devices were accepted and why the others were refused.
        """
        env = get_current_env()
        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            raise ValueError(f"PUBLISH_NOT_FOUND: publish_id={publish_id}")
        if publish.status in (
            PublishStatus.SUCCESS.value,
            PublishStatus.REVOKED.value,
            PublishStatus.REJECTED.value,
        ):
            raise ValueError(
                f"PUBLISH_TERMINAL: publish_id={publish_id} is {publish.status}"
            )

        failed_records = [
            r
            for r in self._publish_record_repo.list_by_publish_id(
                publish_id, tenant, env
            )
            if r.result_status == PublishRecordResult.FAILED.value
            and not is_cleanup_record(r)
        ]

        accepted: list[dict] = []
        skipped: list[dict] = []
        for record in failed_records:
            if not record.device_uuid:
                skipped.append(
                    {
                        "record_id": record.id,
                        "device_uuid": None,
                        "error_code": "DEVICE_NOT_IN_PUBLISH",
                        "message": "record carries no device_uuid",
                    }
                )
                continue
            try:
                result = await self.retry_device(
                    tenant=tenant,
                    publish_id=publish_id,
                    device_uuid=record.device_uuid,
                    operator=operator,
                    max_manual_retries=max_manual_retries,
                )
            except ValueError as exc:
                code, _, detail = str(exc).partition(": ")
                skipped.append(
                    {
                        "record_id": record.id,
                        "device_uuid": record.device_uuid,
                        "error_code": code,
                        "message": detail or code,
                    }
                )
                # A terminal publish cannot take any more retries.
                if code == "PUBLISH_TERMINAL":
                    break
                continue
            accepted.append(
                {
                    "record_id": result["record_id"],
                    "device_uuid": result["device_uuid"],
                    "publish_manual_retry_count": result["publish_manual_retry_count"],
                }
            )

        logger.info(
            f"[retry_failed_devices] publish_id={publish_id} operator={operator} "
            f"accepted={len(accepted)} skipped={len(skipped)}"
        )
        return {
            "publish_id": publish_id,
            "requested": len(failed_records),
            "accepted_count": len(accepted),
            "skipped_count": len(skipped),
            "accepted": accepted,
            "skipped": skipped,
            "max_manual_retries": max_manual_retries,
        }

    async def skip_device(
        self,
        *,
        tenant: str,
        publish_id: int,
        device_uuid: str,
        operator: str,
        reason: str,
    ) -> dict:
        """Accept a device's failure so its publish can continue.

        Only the publish record changes (FAILED -> SKIPPED). The device row is
        left FAILED and no PaaS call is made: this records a decision, it does
        not provision anything.

        Raises ValueError with a stable code prefix for each refusal.
        """
        env = get_current_env()
        logger.info(
            f"[skip_device] publish_id={publish_id}, device_uuid={device_uuid}, "
            f"operator={operator}"
        )

        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            raise ValueError(f"PUBLISH_NOT_FOUND: publish_id={publish_id}")
        if publish.status in (
            PublishStatus.SUCCESS.value,
            PublishStatus.REVOKED.value,
            PublishStatus.REJECTED.value,
        ):
            raise ValueError(
                f"PUBLISH_TERMINAL: publish_id={publish_id} is {publish.status}"
            )

        device = self._device_repo.get_by_device_uuid(
            device_uuid=device_uuid, tenant=tenant, env=env, status=None
        )
        if device is None:
            raise ValueError(f"DEVICE_NOT_IN_PUBLISH: device_uuid={device_uuid}")

        record = self._publish_record_repo.get_by_device_id_and_publish_id(
            device.id, publish_id, tenant, env
        )
        if record is None:
            raise ValueError(
                f"DEVICE_NOT_IN_PUBLISH: device_uuid={device_uuid} "
                f"has no record in publish_id={publish_id}"
            )

        # Idempotent: an already-skipped record is a success, not an error.
        if record.result_status == PublishRecordResult.SKIPPED.value:
            return {
                "publish_id": publish_id,
                "device_uuid": device_uuid,
                "record_id": record.id,
                "already_skipped": True,
            }

        if record.result_status != PublishRecordResult.FAILED.value:
            raise ValueError(
                f"RECORD_NOT_FAILED: record_id={record.id} is {record.result_status}"
            )
        # A record that never ran will re-execute with its stage; skipping it
        # would silently drop a device the publish still owes.
        if is_cleanup_record(record):
            raise ValueError(f"RECORD_NOT_FAILED: record_id={record.id} never executed")

        failure_text = (record.result_message or "").strip()
        message = f"Skipped by {operator}: {reason}"
        if failure_text:
            message = f"{message} (original failure: {failure_text})"

        skipped = self._publish_record_repo.try_mark_skipped(
            record_id=record.id,
            tenant=tenant,
            env=env,
            result_message=message[:4000],
            skip_reason=reason,
            skip_operator=operator,
            skip_at=attempt_started_at(),
            modifier=operator,
        )
        if not skipped:
            # Lost the CAS to a concurrent caller: treat as already done.
            logger.info(
                f"[skip_device] record={record.id} already skipped by another caller"
            )
            return {
                "publish_id": publish_id,
                "device_uuid": device_uuid,
                "record_id": record.id,
                "already_skipped": True,
            }

        logger.warning(
            f"[skip_device] publish_id={publish_id} record={record.id} "
            f"device_uuid={device_uuid} skipped by {operator}: {reason}"
        )
        await self._resume_after_skip(
            tenant=tenant, publish_id=publish_id, operator=operator
        )
        return {
            "publish_id": publish_id,
            "device_uuid": device_uuid,
            "record_id": record.id,
            "already_skipped": False,
            "reason": reason,
        }

    async def skip_failed_devices(
        self,
        *,
        tenant: str,
        publish_id: int,
        operator: str,
        reason: str,
    ) -> dict:
        """Skip every genuine failure of a publish.

        Mirrors ``retry_failed_devices``: per-device outcomes, and one refusal
        never aborts the rest.
        """
        env = get_current_env()
        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            raise ValueError(f"PUBLISH_NOT_FOUND: publish_id={publish_id}")
        if publish.status in (
            PublishStatus.SUCCESS.value,
            PublishStatus.REVOKED.value,
            PublishStatus.REJECTED.value,
        ):
            raise ValueError(
                f"PUBLISH_TERMINAL: publish_id={publish_id} is {publish.status}"
            )

        failed_records = [
            r
            for r in self._publish_record_repo.list_by_publish_id(
                publish_id, tenant, env
            )
            if r.result_status == PublishRecordResult.FAILED.value
            and not is_cleanup_record(r)
        ]

        skipped: list[dict] = []
        failed: list[dict] = []
        for record in failed_records:
            if not record.device_uuid:
                failed.append(
                    {
                        "record_id": record.id,
                        "device_uuid": None,
                        "error_code": "DEVICE_NOT_IN_PUBLISH",
                        "message": "record carries no device_uuid",
                    }
                )
                continue
            try:
                result = await self.skip_device(
                    tenant=tenant,
                    publish_id=publish_id,
                    device_uuid=record.device_uuid,
                    operator=operator,
                    reason=reason,
                )
            except ValueError as exc:
                code, _, detail = str(exc).partition(": ")
                failed.append(
                    {
                        "record_id": record.id,
                        "device_uuid": record.device_uuid,
                        "error_code": code,
                        "message": detail or code,
                    }
                )
                if code == "PUBLISH_TERMINAL":
                    break
                continue
            skipped.append(
                {
                    "record_id": result["record_id"],
                    "device_uuid": result["device_uuid"],
                    "reason": reason,
                }
            )

        logger.warning(
            f"[skip_failed_devices] publish_id={publish_id} operator={operator} "
            f"skipped={len(skipped)} failed={len(failed)}"
        )
        return {
            "publish_id": publish_id,
            "requested": len(failed_records),
            "skipped_count": len(skipped),
            "failed_count": len(failed),
            "skipped": skipped,
            "failed": failed,
        }

    async def _resume_after_skip(
        self, *, tenant: str, publish_id: int, operator: str
    ) -> None:
        """Make a FAILED publish able to continue after a device was skipped.

        Skipping one record is not enough. When a stage fails,
        ``_check_stage_advancement`` rewrites every still-PENDING record of
        *all* batches to FAILED. Those records never ran, so:
          * they keep the batch looking failed, and
          * they are no longer PENDING, so a later batch would execute zero
            devices while reporting success.
        This rolls those records back, re-opens the failed batches, and lets the
        normal completion path advance the publish.
        """
        env = get_current_env()

        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None or publish.status != PublishStatus.FAILED.value:
            return

        # 1. Roll back records that only failed because their stage failed.
        for rec in self._publish_record_repo.list_by_publish_id(
            publish_id, tenant, env
        ):
            if rec.result_status != PublishRecordResult.FAILED.value:
                continue
            if not is_cleanup_record(rec):
                continue
            config = dict(rec.extra_config or {})
            config.pop("cleanup_reason", None)
            self._publish_record_repo.update_result(
                record_id=rec.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PENDING.value,
                result_message=None,
                modifier=operator,
            )
            self._publish_record_repo.update_extra_config(
                record_id=rec.id,
                tenant=tenant,
                env=env,
                extra_config=config,
                modifier=operator,
            )

        # 2. Re-open batches that were failed; completed ones stay untouched.
        batches = self._publish_batch_repo.list_by_publish_id(publish_id, tenant, env)
        for batch in batches:
            if batch.status == BatchStatus.FAILED.value:
                self._publish_batch_repo.update_status(
                    batch_id=batch.id,
                    tenant=tenant,
                    env=env,
                    status=BatchStatus.PENDING.value,
                    modifier=operator,
                )

        # 3. Move the publish back to ACTIVE (compare-and-set: one winner).
        won = self._publish_repo.update_status(
            publish_id=publish_id,
            tenant=tenant,
            env=env,
            status=PublishStatus.ACTIVE.value,
            modifier=operator,
            expected_status=PublishStatus.FAILED.value,
        )
        if not won:
            logger.info(
                f"[skip] publish_id={publish_id} already resumed by another caller"
            )
            return
        logger.warning(
            f"[skip] publish_id={publish_id} FAILED -> ACTIVE after skip by "
            f"{operator}; re-driving stage"
        )

        # 4. Re-evaluate the batches: completed batches now advance the stage.
        for batch in batches:
            await self._check_batch_completion(
                tenant=tenant,
                batch_id=batch.id,
                publish_id=publish_id,
            )

    async def retry_publish(
        self,
        tenant: str,
        publish_id: int,
        operator: str,
        request_id: str,
        config: PublishConfig | None = None,
    ) -> PublishResponse:
        """Retry a failed publish by creating a new publish.

        Creates a new publish with the same bot_id, publish_type, and config
        as the original failed publish. The new publish starts in PENDING status.

        Args:
            tenant: Tenant name for isolation
            publish_id: ID of the FAILED publish to retry
            operator: User retrying the publish
            request_id: Request ID for correlation
            config: Optional new config (uses original if not provided)

        Returns:
            PublishResponse for the newly created publish

        Raises:
            PublishNotFoundError: Original publish not found
            ValueError: Original publish is not in FAILED status
            ValueError: Bot has concurrent active publish
        """
        logger.info(
            f"[retry_publish] original_publish_id={publish_id}, operator={operator}, "
            f"request_id={request_id}"
        )

        original, _ = self._get_publish_and_bot_record(tenant, publish_id)
        if original is None:
            raise PublishNotFoundError(publish_id)

        # Verify original is in FAILED status
        if original.status != PublishStatus.FAILED.value:
            raise ValueError(
                f"Cannot retry publish in status '{original.status}'. "
                f"Retry is only valid for FAILED publishes. "
                f"Create a new publish to retry from other terminal states."
            )

        # Create new publish with same parameters
        new_publish = await self.create_publish(
            tenant=tenant,
            bot_id=original.bot_id,
            publish_type=PublishType(original.publish_type),
            operator=operator,
            request_id=request_id,
            config=config or _extra_config_to_publish_config(original.extra_config),
        )

        logger.info(
            f"[retry_publish] Created new publish {new_publish.id} "
            f"to retry failed publish {publish_id}"
        )

        return new_publish

    async def list_publishes(
        self,
        tenant: str,
        bot_id: int | None = None,
        status: PublishStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> list[PublishResponse]:
        """List publishes for tenant with optional filtering."""
        env = get_current_env()
        logger.info(
            f"[list_publishes] tenant={tenant}, env={env}, bot={bot_id}, status={status}"
        )

        repo = self._publish_repo
        records = (
            repo.list_by_bot_id(bot_id=bot_id, tenant=tenant, env=env) if bot_id else []
        )

        results = []
        for publish_record in records:
            # Verify tenant
            bot = await self._bot_service.get_bot(
                tenant=tenant, bot_id=publish_record.bot_id, include_status=False
            )
            if bot is None:
                continue

            if status is not None and publish_record.status != status.value:
                continue

            current_stage = self._get_current_stage(tenant, publish_record.id)
            results.append(
                PublishResponse(
                    id=publish_record.id,
                    bot_id=publish_record.bot_id,
                    publish_type=publish_record.publish_type,
                    status=publish_record.status,
                    stage=current_stage,
                    extra_config=_extra_config_to_publish_config(
                        publish_record.extra_config
                    ),
                    creator=publish_record.creator,
                    modifier=publish_record.modifier,
                    gmt_create=publish_record.gmt_create,
                    gmt_modified=publish_record.gmt_modified,
                )
            )

        # Simple pagination
        start = (page - 1) * page_size
        end = start + page_size

        return results[start:end]

    async def list_publishes_by_bot_uuid(
        self,
        tenant: str,
        bot_uuid: str,
    ) -> list[BotPublishSummary]:
        """List every publish workflow tied to a bot_uuid, newest first.

        Backs ``GET /api/v1/bots/{bot_uuid}/publishes``. A bot_uuid may map to
        several bot records (distinct statuses across its lifecycle); the union
        of their publishes is returned so an idempotency caller can difference
        the bot's complete workflow history — including workflows already in a
        terminal state — not just the currently-active one. Returns ``[]`` when
        the bot_uuid is unknown (the router turns that into a 404).

        Soft-deleted bot records are included: a successful DESTROY soft-deletes
        the bot, and its DESTROY workflow must stay visible so a crash-resumed
        destroy operation adopts it instead of re-issuing against a gone bot.
        """
        env = get_current_env()
        bot_records = self._bot_repo.list_by_bot_uuid_including_deleted(
            bot_uuid=bot_uuid, tenant=tenant, env=env
        )
        if not bot_records:
            return []

        summaries: list[BotPublishSummary] = []
        for bot_record in bot_records:
            for publish_record in self._publish_repo.list_by_bot_id(
                bot_id=bot_record.id, tenant=tenant, env=env
            ):
                summaries.append(
                    BotPublishSummary(
                        id=publish_record.id,
                        bot_id=publish_record.bot_id,
                        publish_type=publish_record.publish_type,
                        status=publish_record.status,
                        gmt_create=publish_record.gmt_create,
                    )
                )

        # Newest first by workflow id (monotonic), so adopt-by-query picks the
        # most recent matching workflow deterministically.
        summaries.sort(key=lambda s: s.id, reverse=True)
        return summaries

    # ====================================================================
    # EXECUTION ENGINE - BATCH PROCESSING AND DEVICE DRAIN
    # ====================================================================
    async def execute_stage(
        self,
        tenant: str,
        publish_id: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
        current_stage: str | None = None,
        batches: list[PublishBatchRecord] | None = None,
    ) -> DrainResult:
        """
        Execute current stage batches with device drain and rolling update.

        Per D-03: Graceful drain with device status transitions
        Per D-04: Configurable drain timeout (default 30s)
        Per D-01: Batch processing with cooldown between batches

        Flow:
        1. Get publish and current stage info
        2. Get batches for current stage
        3. For each batch:
           a. For each device in batch: execute operation (update/restart/scale)
           b. Cooldown between batches
        4. On success: transition to next stage or SUCCESS

        Args:
            tenant: Tenant name for isolation
            publish_id: Publish ID to execute
            operator: User executing the stage
            publish_record: Pre-fetched publish record (skips DB query if provided)
            current_stage: Pre-fetched current stage (skips DB query if provided)
            batches: Pre-fetched pending batches (skips DB query if provided)

        Returns:
            DrainResult with execution status
        """
        env = get_current_env()
        logger.info(
            f"[execute_stage] publish_id={publish_id} operator={operator} "
            f"stage={current_stage} batches={len(batches) if batches else '?'} "
            f"publish_status={publish_record.status if publish_record else '?'}"
        )

        if publish_record is None:
            publish_record, bot_record = self._get_publish_and_bot_record(
                tenant, publish_id
            )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        queued_result = self._refuse_queued_execution(publish_record, tenant, env)
        if queued_result is not None:
            return queued_result

        if publish_record.status != PublishStatus.ACTIVE.value:
            raise ValueError(
                f"Cannot execute stage in status '{publish_record.status}'. "
                f"Expected status: ACTIVE"
            )

        if current_stage is None or batches is None:
            current_stage, batches = self._get_pending_batches(tenant, publish_id)

        if not batches:
            logger.info(
                f"No pending batches for publish {publish_id}, stage={current_stage}"
            )
            return DrainResult(
                success=True,
                sessions_remaining=0,
                duration_seconds=0.0,
                timeout_reached=False,
            )

        if bot_record is None:
            bot_repo = self._bot_repo
            bot_record = bot_repo.get_by_id(
                publish_record.bot_id, tenant=tenant, env=env
            )

        batch_repo = self._publish_batch_repo

        # Get drain timeout from config (default 30s per D-04)
        publish_config = PublishConfig.model_validate(publish_record.extra_config or {})
        drain_timeout = publish_config.drain_timeout_seconds
        total_processed = 0
        total_failed = 0
        batch_start_time = datetime.now()

        for batch in batches:
            logger.info(
                f"Processing batch {batch.batch_index}: capacity={batch.batch_capacity}, "
                f"stage={batch.stage}"
            )

            # Mark batch as RUNNING when starting
            batch_repo.update_status(
                batch_id=batch.id,
                tenant=tenant,
                env=env,
                status=BatchStatus.RUNNING.value,
                modifier=operator,
            )

            # ChangeFlow pre-check hook (observe-only, fire-and-forget).
            # Advisory only — must never gate the batch. Skips itself when no
            # cf.change_id was persisted by register.
            self._fire_on_pre_check(
                tenant=tenant,
                env=env,
                publish_id=publish_id,
                publish_record=publish_record,
                batch=batch,
            )

            batch_result = await self._execute_batch(
                tenant=tenant,
                publish_id=publish_id,
                batch=batch,
                publish_type=publish_record.publish_type,
                drain_timeout=drain_timeout,
                batch_repo=batch_repo,
                operator=operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
            total_processed += batch_result.processed_count
            total_failed += batch_result.failed_count

            # Check if any records in this batch are still awaiting callback
            record_repo = self._publish_record_repo
            counts = record_repo.count_records_by_batch_id(batch.id, tenant, env)
            has_pending_callbacks = counts.get("PROCESSING", 0) > 0

            if not has_pending_callbacks:
                # All records dispatched inline — mark batch COMPLETED/FAILED now.
                # BUT: the callback handler (running in a background thread) may
                # have already set the batch to FAILED.  If we overwrite FAILED
                # with COMPLETED here the publish will incorrectly auto-complete
                # to SUCCESS.  Check the current batch status first and preserve
                # a terminal status that was set by the callback handler.
                current_batch = batch_repo.get_by_id(batch.id, tenant, env)
                if current_batch and current_batch.status == BatchStatus.FAILED.value:
                    # Callback already set batch to FAILED — count the failures
                    # but do NOT overwrite the terminal status
                    failed_in_batch = counts.get("FAILED", 0)
                    total_failed += failed_in_batch
                    logger.info(
                        f"Batch {batch.id} already FAILED via callback "
                        f"({failed_in_batch} failed records), preserving callback result"
                    )
                elif (
                    current_batch
                    and current_batch.status == BatchStatus.COMPLETED.value
                ):
                    # Callback already set batch to COMPLETED — nothing to do
                    logger.info(
                        f"Batch {batch.id} already COMPLETED via callback, "
                        f"preserving callback result"
                    )
                else:
                    batch_status = (
                        BatchStatus.COMPLETED.value
                        if batch_result.success
                        else BatchStatus.FAILED.value
                    )
                    batch_repo.update_status(
                        batch_id=batch.id,
                        tenant=tenant,
                        env=env,
                        status=batch_status,
                        modifier=operator,
                    )
            else:
                # Async hooks dispatched — batch stays RUNNING until callbacks complete
                logger.info(
                    f"Batch {batch.id} has {counts.get('PROCESSING', 0)} async records, "
                    f"staying RUNNING until callbacks complete"
                )

            # Cooldown between batches (per D-01)
            if batch.cooldown_seconds > 0 and batch != batches[-1]:
                cooldown = batch.cooldown_seconds
                if is_paas_mock_mode():
                    cooldown = min(cooldown, 1)
                logger.info(f"Cooldown for {cooldown}s between batches")
                await asyncio.sleep(cooldown)

        duration = (datetime.now() - batch_start_time).total_seconds()

        logger.info(
            f"Stage execution dispatched: processed={total_processed}, "
            f"failed={total_failed}, duration={duration:.1f}s"
        )

        # Check if any batches are still RUNNING (awaiting async callbacks)
        all_batches = batch_repo.list_by_publish_id(publish_id, tenant, env)
        stage_batches = (
            [b for b in all_batches if b.stage == current_stage]
            if current_stage
            else all_batches
        )
        has_running_batches = any(
            b.status == BatchStatus.RUNNING.value for b in stage_batches
        )

        if has_running_batches:
            # Async hooks in flight — callback handler will drive stage advancement
            logger.info(
                f"Stage {current_stage} has running batches awaiting callbacks, "
                f"returning without advancing"
            )
            return DrainResult(
                success=True,
                sessions_remaining=0,
                duration_seconds=duration,
                timeout_reached=False,
            )

        # All batches completed inline (no async hooks) — advance state chain
        all_success = total_failed == 0

        if not all_success:
            # Stage failed - transition to FAILED
            repo = self._publish_repo
            repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=PublishStatus.FAILED.value,
                modifier=operator,
            )

            # D-01: Transition bot to FAILED status for CREATE publish failures
            from secbaas.community.api.device_manage import DeviceStatus

            if publish_record.publish_type == PublishType.CREATE.value:
                if bot_record and bot_record.status == BotStatus.PENDING.value:
                    bot_repo = self._bot_repo
                    logger.info(
                        f"[bot_failed] bot_id={bot_record.id} transitioning to FAILED "
                        f"due to CREATE publish failure publish_id={publish_id}"
                    )
                    bot_repo.update_status(
                        bot_id=bot_record.id,
                        tenant=tenant,
                        env=env,
                        status=BotStatus.FAILED.value,
                        modifier=operator,
                    )
            elif publish_record.publish_type == PublishType.STOP.value:
                if bot_record:
                    bot_repo = self._bot_repo
                    bot_repo.update_status(
                        bot_id=bot_record.id,
                        tenant=tenant,
                        env=env,
                        status=BotStatus.ACTIVE.value,
                        modifier=operator,
                    )
            elif publish_record.publish_type == PublishType.DESTROY.value:
                if bot_record:
                    bot_repo = self._bot_repo
                    logger.warning(
                        f"[destroy_failed_cleanup] bot_id={bot_record.id} "
                        f"releasing despite DESTROY publish failure publish_id={publish_id}"
                    )
                    bot_repo.complete_destroy(
                        bot_id=bot_record.id,
                        tenant=tenant,
                        env=env,
                        modifier=operator,
                    )
                    device_repo = self._device_repo
                    devices = device_repo.list_by_bot_id(
                        bot_id=bot_record.id, tenant=tenant, env=env
                    )
                    for device in devices:
                        try:
                            device_repo.update_status_by_device_uuid(
                                device_uuid=device.device_uuid,
                                tenant=tenant,
                                env=env,
                                status=DeviceStatus.RELEASED.value,
                            )
                            device_repo.soft_delete_by_device_uuid(
                                device_uuid=device.device_uuid,
                                tenant=tenant,
                                env=env,
                                modifier=operator,
                            )
                        except Exception as e:
                            logger.warning(
                                f"[destroy_failed_cleanup] device={device.device_uuid} "
                                f"cleanup failed: {e}"
                            )
            # If UPDATE type, clean up orphaned PENDING clone to free UK slot
            elif publish_record.publish_type == PublishType.UPDATE.value:
                self._cleanup_pending_clone_on_update_failure(
                    tenant=tenant,
                    publish_id=publish_id,
                    operator=operator,
                )

            # Mark remaining PENDING records as FAILED (pre-created records in
            # stages/batches that never executed)
            try:
                from secbaas.community.api.publish_manage import PublishRecordResult

                all_batches = batch_repo.list_by_publish_id(publish_id, tenant, env)
                for b in all_batches:
                    pending = record_repo.list_by_publish_id_and_batch_id(
                        publish_id,
                        b.id,
                        tenant,
                        env,
                        status=PublishRecordResult.PENDING.value,
                    )
                    for rec in pending:
                        record_repo.update_result(
                            record_id=rec.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.FAILED.value,
                            result_message=(
                                "Publish marked as FAILED before this record "
                                "could be processed"
                            ),
                            modifier=operator,
                        )
            except Exception as cleanup_err:
                logger.warning(
                    f"[execute_stage] Failed to cleanup PENDING records "
                    f"for publish_id={publish_id}: {cleanup_err}"
                )

            await self._fire_on_publish_terminal(
                tenant=tenant,
                env=env,
                publish_id=publish_id,
                status=PublishStatus.FAILED.value,
                reason="stage execution failed",
                operator=operator,
                publish_record=publish_record,
            )
            # A DESTROY queued behind this publish can proceed now.
            await self._dispatch_publishes_waiting_on(tenant, env, publish_id, operator)

            return DrainResult(
                success=False,
                sessions_remaining=0,
                duration_seconds=duration,
                timeout_reached=False,
            )

        # Check if there are more stages after this one
        next_stage, next_batches = self._get_pending_batches(tenant, publish_id)

        if next_batches:
            # More stages exist - always pause for stage gate approval
            logger.info(
                f"[stage_gate] publish_id={publish_id} stage={current_stage} "
                f"complete, transitioning to APPROVING"
            )
            repo = self._publish_repo
            repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=PublishStatus.APPROVING.value,
                modifier=operator,
            )
        else:
            # All stages complete - check auto-complete
            if publish_config.auto_complete:
                logger.info(
                    f"[auto_complete] publish_id={publish_id} auto-completing: "
                    f"all stages succeeded and auto_complete=True"
                )
                await self.complete_publish(
                    tenant=tenant,
                    publish_id=publish_id,
                    operator=operator,
                    publish_record=publish_record,
                    bot_record=bot_record,
                )

        return DrainResult(
            success=all_success,
            sessions_remaining=0,
            duration_seconds=duration,
            timeout_reached=False,
        )

    async def _execute_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        publish_type: str,
        drain_timeout: int,
        batch_repo: Any,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """Execute a single batch: process each device with appropriate operation.

        Device Operation Flows by PublishType:
        ┌──────────────┬────────────────────────────────────────────────────────────────┐
        │ PublishType  │ Device Operations                                              │
        ├──────────────┼────────────────────────────────────────────────────────────────┤
        │ CREATE       │ Query PENDING devices → start each → record CREATE event       │
        │ UPDATE       │ ACTIVE → UPDATING → drain → destroy → create new → start       │
        │ UPDATE_DEVICE│ ACTIVE → UPDATING → drain → destroy → create new → start       │
        │ RESTART      │ ACTIVE → UPDATING → drain → restart → record RESTART event     │
        │ SCALE_UP     │ Create new devices from template → start each → CREATE event   │
        │ SCALE_DOWN   │ ACTIVE → UPDATING → destroy oldest → record DESTROY event      │
        │ DESTROY      │ ACTIVE → UPDATING → drain → destroy → DESTROY event → cleanup  │
        └──────────────┴────────────────────────────────────────────────────────────────┘

        Device Status Transitions (Per D-08):
        ┌──────────────┬────────────────────────────────────────────────────────────────┐
        │ Operation    │ Device Status Transitions                                     │
        ├──────────────┼────────────────────────────────────────────────────────────────┤
        │ CREATE       │ PENDING → ACTIVE (via DeviceService.start())                    │
        │ UPDATE       │ ACTIVE → UPDATING → (destroyed) → new device PENDING → ACTIVE  │
        │ UPDATE_DEVICE│ ACTIVE → UPDATING → (destroyed) → new device PENDING → ACTIVE  │
        │ RESTART      │ ACTIVE → UPDATING → ACTIVE (after restart)                     │
        │ SCALE_UP     │ New device PENDING → ACTIVE (create + start)                   │
        │ SCALE_DOWN   │ ACTIVE → UPDATING → RELEASED (destroy)                         │
        │ DESTROY      │ ACTIVE → UPDATING → RELEASED (destroy) + bot-device rel delete │
        └──────────────┴────────────────────────────────────────────────────────────────┘

        Batch Status Transitions:
        - PENDING → RUNNING (when batch execution starts)
        - RUNNING → COMPLETED (all devices processed successfully)
        - RUNNING → FAILED (any device operation fails)

        Per D-08: Device status transitions ACTIVE→UPDATING→TERMINATING

        Args:
            tenant: Tenant name for isolation
            publish_id: Publish operation ID
            batch: Batch to execute (contains batch_capacity, stage info)
            publish_type: Type of publish operation
            drain_timeout: Seconds to wait for session drain
            batch_repo: Repository for batch status updates
            modifier: User ID for audit trail

        Returns:
            BatchResult with success status, processed/failed counts, and error message
        """
        logger.info(
            f"Executing batch {batch.batch_index} with {batch.batch_capacity} devices"
        )

        # Determine operation type
        if publish_type == PublishType.CREATE.value:
            return await self._execute_create_batch(
                tenant,
                publish_id,
                batch,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type == PublishType.UPDATE.value:
            return await self._execute_update_batch(
                tenant,
                publish_id,
                batch,
                drain_timeout,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type == PublishType.RESTART.value:
            return await self._execute_restart_batch(
                tenant,
                publish_id,
                batch,
                drain_timeout,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type in (PublishType.SCALE_UP.value, PublishType.SCALE_DOWN.value):
            return await self._execute_scale_batch(
                tenant,
                publish_id,
                batch,
                publish_type,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type == PublishType.DESTROY.value:
            return await self._execute_destroy_batch(
                tenant,
                publish_id,
                batch,
                drain_timeout,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type == PublishType.STOP.value:
            return await self._execute_stop_batch(
                tenant,
                publish_id,
                batch,
                drain_timeout,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        elif publish_type == PublishType.UPDATE_DEVICE.value:
            # UPDATE_DEVICE reuses _execute_update_batch device-level logic
            # (drain → destroy → create new → start). target_bot_id is not set,
            # so _execute_update_batch falls back to current bot record config.
            return await self._execute_update_batch(
                tenant,
                publish_id,
                batch,
                drain_timeout,
                operator,
                publish_record=publish_record,
                bot_record=bot_record,
            )
        else:
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=batch.batch_capacity,
                error_message=f"Unknown publish type: {publish_type}",
            )

    def _abandon_undispatched_records(
        self,
        records: list[Any],
        tenant: str,
        env: str,
        publish_id: int,
        operator: str,
    ) -> int:
        """Fail records whose publish ended before their device was started.

        A publish that reached a terminal status (rejected, failed, swept as
        stale, superseded) must not dispatch any more sandboxes: the device it
        starts would belong to a publish nobody finishes, and a delete queued
        behind it would have to chase that sandbox later. Returns the number of
        records failed — zero while the publish is still running.
        """
        current = self._publish_repo.get_by_id(publish_id, tenant, env)
        if current is not None and current.status not in _TERMINAL_PUBLISH_STATUSES:
            return 0
        logger.warning(
            f"[create_batch] publish_id={publish_id} is no longer running "
            f"(status={getattr(current, 'status', 'missing')}); "
            f"failing {len(records)} undispatched device record(s)"
        )
        for undispatched in records:
            self._publish_record_repo.update_result(
                record_id=undispatched.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.FAILED.value,
                result_message="Publish is no longer running; device was not started",
                modifier=operator,
            )
        return len(records)

    async def _execute_create_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """Execute CREATE batch: start existing PENDING devices for the bot."""
        env = get_current_env()
        from secbaas.community.api.device_manage import DeviceStatus

        logger.info(
            f"[create_batch] publish_id={publish_id} batch={batch.batch_index}/{batch.batch_capacity}"
        )

        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)
        if bot_record is None:
            bot_repo = self._bot_repo
            bot_record = bot_repo.get_by_id(
                publish_record.bot_id, tenant=tenant, env=env
            )

        if not bot_record:
            logger.error(f"Bot not found: {publish_record.bot_id}")
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=batch.batch_capacity,
                error_message=f"Bot not found: {publish_record.bot_id}",
            )

        device_repo = self._device_repo
        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        logger.info(
            f"[create_batch] publish_id={publish_id} batch={batch.batch_index} "
            f"pending_records={len(pending_records)}"
        )

        processed = 0
        failed = 0

        for position, record in enumerate(pending_records):
            # A publish that already ended must not dispatch more sandboxes.
            ended = self._abandon_undispatched_records(
                pending_records[position:], tenant, env, publish_id, operator
            )
            if ended:
                failed += ended
                break

            device = device_map.get(record.device_id) if record.device_id else None
            if not device:
                logger.warning(
                    f"Skipping record {record.id}: device not found "
                    f"(device_id={record.device_id})"
                )
                continue

            record_repo.update_result(
                record_id=record.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PROCESSING.value,
                modifier=operator,
            )
            try:
                logger.info(
                    f"[start_batch] Calling start_device for device "
                    f"id={device.id} uuid={device.device_uuid}"
                )
                result = await self._device_service.start_device(
                    tenant=tenant,
                    device_uuid=device.device_uuid,
                    modifier=operator,
                    publish_id=publish_id,
                )
                logger.info(
                    f"[start_batch] start_device result: type={type(result).__name__}, "
                    f"status={getattr(result, 'status', 'N/A')}"
                )

                if result.status == DeviceStatus.FAILED.value:
                    retried = await self._drive_record_attempt(
                        record=record,
                        tenant=tenant,
                        operator=operator,
                        publish_id=publish_id,
                        failure_reason=(result.err_msg or "Device start failed"),
                    )
                    if retried:
                        logger.warning(
                            f"[start_batch] retrying device {device.device_uuid} "
                            f"after failure: {result.err_msg}"
                        )
                        continue
                    failed += 1
                    logger.error(
                        f"Device {device.device_uuid} start failed: {result.err_msg}"
                    )
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.FAILED.value,
                        result_message=(result.err_msg or "Device start failed")[:4000],
                        modifier=operator,
                    )
                elif result.status == DeviceStatus.ACTIVE.value:
                    processed += 1
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.SUCCESS.value,
                        result_message="Device started successfully",
                        modifier=operator,
                    )
                else:
                    logger.info(
                        f"Device {device.device_uuid} start hook dispatched async, "
                        f"awaiting callback"
                    )

            except Exception as e:
                retried = await self._drive_record_attempt(
                    record=record,
                    tenant=tenant,
                    operator=operator,
                    publish_id=publish_id,
                    failure_reason=str(e),
                )
                if retried:
                    logger.warning(
                        f"[start_batch] retrying device {device.id} after exception: {e}"
                    )
                    continue
                failed += 1
                logger.error(f"Failed to start device {device.id}: {e}")
                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.FAILED.value,
                    result_message=str(e)[:4000],
                    modifier=operator,
                )

        logger.info(
            f"[create_batch] batch={batch.batch_index} complete: "
            f"processed={processed} failed={failed} publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0,
            processed_count=processed,
            failed_count=failed,
            error_message=None if failed == 0 else f"{failed} devices failed",
        )

    async def _execute_update_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        drain_timeout: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """
        Execute UPDATE batch: drain, update device config, restart in-place.

        Per D-03: Graceful drain with UPDATING status.
        Devices reuse existing records — config is updated to the new BotConfig
        from the target bot record, then restarted via DeviceService.restart_device().
        Bot-device relationships remain intact during execution; transfer happens
        at complete_publish.
        """
        env = get_current_env()
        from secbaas.community.api.bot_manage import BotConfig
        from secbaas.community.api.device_manage import DeviceConfig, DeviceStatus

        logger.info(f"Executing UPDATE batch {batch.batch_index}")

        device_repo = self._device_repo
        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        if bot_record is None:
            bot_repo = self._bot_repo
            bot_record = bot_repo.get_by_id(
                publish_record.bot_id, tenant=tenant, env=env
            )

        if not bot_record:
            logger.error(f"Bot not found: {publish_record.bot_id}")
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=batch.batch_capacity,
                error_message=f"Bot not found: {publish_record.bot_id}",
            )

        # Get target bot record (new PENDING bot created during create_publish)
        target_bot_id = (publish_record.extra_config or {}).get("target_bot_id")
        if target_bot_id:
            bot_repo = self._bot_repo
            target_bot_record = bot_repo.get_by_id(
                target_bot_id, tenant=tenant, env=env
            )
        else:
            target_bot_record = bot_record
            logger.warning(
                "No target_bot_id in publish extra_config, "
                "using current bot record for config"
            )

        # Derive new BotConfig from target bot record
        new_bot_config = (
            BotConfig.model_validate(target_bot_record.extra_config)
            if target_bot_record and target_bot_record.extra_config
            else BotConfig()
        )

        # UPDATE_DEVICE has no target Bot row. Its immutable publish snapshot
        # must win over the current Bot configuration, which can still contain
        # an older image (or change while an approval is pending).
        publish_config = publish_record.extra_config or {}
        if "deploy_config" in publish_config:
            from secbaas.community.api.device_manage import DeployConfig

            snapshot = publish_config["deploy_config"]
            new_bot_config.deploy_config = (
                DeployConfig.model_validate(snapshot) if snapshot is not None else None
            )

        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        if not pending_records:
            # A batch can reach here with nothing PENDING while still holding
            # FAILED records: stage cleanup flips every never-run record to
            # FAILED, and only the recovered stage's own batch is requeued.
            # Reporting success would mark this batch COMPLETED and let
            # complete_publish emit SUCCESS over a FAILED record, so the
            # publish would claim a result the batch never achieved.
            unresolved = [
                r
                for r in record_repo.list_by_publish_id_and_batch_id(
                    publish_id, batch.id, tenant, env
                )
                if r.result_status
                in (
                    PublishRecordResult.FAILED.value,
                    PublishRecordResult.PROCESSING.value,
                )
            ]
            if unresolved:
                logger.warning(
                    f"[update_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                    f"publish_id={publish_record.id} has "
                    f"{len(unresolved)} unresolved record(s) — not completing"
                )
                return BatchResult(
                    success=False,
                    processed_count=0,
                    failed_count=len(unresolved),
                    error_message=(
                        f"{len(unresolved)} unresolved record(s) in a batch "
                        f"with nothing to dispatch"
                    ),
                )
            logger.warning(
                f"[update_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                f"publish_id={publish_record.id} bot_id={publish_record.bot_id}"
            )
            return BatchResult(success=True, processed_count=0, failed_count=0)

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        processed = 0
        failed = 0

        for record in pending_records:
            device_record = (
                device_map.get(record.device_id) if record.device_id else None
            )
            if not device_record:
                logger.warning(
                    f"Skipping record {record.id}: device not found "
                    f"(device_id={record.device_id})"
                )
                continue

            image_config_ready = False
            try:
                logger.info(
                    f"Setting device {device_record.id} (uuid={device_record.device_uuid}, "
                    f"publish_id={publish_record.id}) to UPDATING"
                )
                device_repo.update_status_by_device_uuid(
                    device_uuid=device_record.device_uuid,
                    tenant=tenant,
                    env=env,
                    status=DeviceStatus.UPDATING.value,
                )

                new_device_extra_config = DeviceConfig(
                    template_uuid=target_bot_record.template_uuid
                    if target_bot_record
                    else bot_record.template_uuid,
                    deploy_config=new_bot_config.deploy_config,
                )
                updated_rows = device_repo.update_device(
                    device_id=device_record.id,
                    tenant=tenant,
                    env=env,
                    extra_config=new_device_extra_config.model_dump(exclude_none=True),
                    modifier=operator,
                )
                if updated_rows == 0:
                    logger.warning(
                        f"Device configuration update affected no rows "
                        f"(device_id={device_record.id}, publish_id={publish_record.id}, "
                        f"tenant={tenant}, env={env})"
                    )
                image_config_ready = True
                # Only expose PROCESSING after the configuration write returns
                # without raising; a zero-row result is warning-only.
                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.PROCESSING.value,
                    modifier=operator,
                )
                logger.info(
                    f"Device {device_record.id} config updated to new BotConfig"
                )

                drain_result = await self._drain_device(
                    tenant=tenant,
                    device_id=device_record.id,
                    timeout_seconds=drain_timeout,
                )

                if not drain_result.success:
                    logger.warning(
                        f"Device {device_record.id} drain timed out with "
                        f"{drain_result.sessions_remaining} sessions remaining"
                    )

                logger.info(f"Updating device {device_record.device_uuid} in-place")
                update_result = await self._device_service.update_device(
                    tenant=tenant,
                    device_uuid=device_record.device_uuid,
                    modifier=operator,
                    publish_id=publish_id,
                )

                if update_result.status == DeviceStatus.FAILED.value:
                    raise ValueError(
                        f"Device update failed for {device_record.device_uuid}: "
                        f"{update_result.err_msg or 'unknown error'}"
                    )
                elif update_result.status == DeviceStatus.ACTIVE.value:
                    processed += 1
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.SUCCESS.value,
                        result_message="Device updated successfully",
                        modifier=operator,
                    )
                else:
                    logger.info(
                        f"Device {device_record.device_uuid} update hook dispatched async"
                    )

            except Exception as e:
                # Never retry provider provisioning with stale configuration
                # after a failed persistence write.
                retried = image_config_ready and await self._drive_record_attempt(
                    record=record,
                    tenant=tenant,
                    operator=operator,
                    publish_id=publish_id,
                    failure_reason=str(e),
                )
                if retried:
                    logger.warning(
                        f"[update_batch] retrying device {device_record.device_uuid} "
                        f"after failure: {e}"
                    )
                    continue
                failed += 1
                logger.error(f"Failed to update device {device_record.id}: {e}")

                try:
                    device_repo.update_status_by_device_uuid(
                        device_uuid=device_record.device_uuid,
                        tenant=tenant,
                        env=env,
                        status=DeviceStatus.FAILED.value,
                    )
                except Exception as rollback_err:
                    logger.error(
                        f"Failed to roll back status for device {device_record.id}: {rollback_err}"
                    )

                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.FAILED.value,
                    result_message=str(e)[:4000],
                    modifier=operator,
                )

        logger.info(
            f"[update_batch] batch={batch.batch_index} complete: "
            f"processed={processed} failed={failed} publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0,
            processed_count=processed,
            failed_count=failed,
            error_message=None if failed == 0 else f"{failed} devices failed",
        )

    async def _execute_restart_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        drain_timeout: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """Execute RESTART batch: drain and restart each device."""
        env = get_current_env()
        from secbaas.community.api.device_manage import DeviceStatus

        logger.info(
            f"[restart_batch] publish_id={publish_id} batch={batch.batch_index}/{batch.batch_capacity}"
        )

        device_repo = self._device_repo
        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        if not pending_records:
            logger.warning(
                f"[restart_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                f"publish_id={publish_id} bot_id={publish_record.bot_id}"
            )
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=0,
                error_message=f"No pending records found for batch {batch.batch_index}",
            )

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        processed = 0
        failed = 0

        for record in pending_records:
            device_record = (
                device_map.get(record.device_id) if record.device_id else None
            )
            if not device_record:
                logger.warning(
                    f"Skipping record {record.id}: device not found "
                    f"(device_id={record.device_id})"
                )
                continue

            record_repo.update_result(
                record_id=record.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PROCESSING.value,
                modifier=operator,
            )
            try:
                device_repo.update_status_by_device_uuid(
                    device_uuid=device_record.device_uuid,
                    tenant=tenant,
                    env=env,
                    status=DeviceStatus.UPDATING.value,
                )

                await self._drain_device(
                    tenant=tenant,
                    device_id=device_record.id,
                    timeout_seconds=drain_timeout,
                )

                restart_result = await self._device_service.restart_device(
                    tenant=tenant,
                    device_uuid=device_record.device_uuid,
                    modifier=operator,
                    publish_id=publish_id,
                )

                if restart_result.status == DeviceStatus.FAILED.value:
                    raise ValueError(
                        f"Device restart failed for {device_record.device_uuid}: "
                        f"{restart_result.err_msg or 'unknown error'}"
                    )
                elif restart_result.status == DeviceStatus.ACTIVE.value:
                    processed += 1
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.SUCCESS.value,
                        result_message="Device restarted successfully",
                        modifier=operator,
                    )
                else:
                    logger.info(
                        f"Device {device_record.device_uuid} restart hook dispatched async"
                    )

            except Exception as e:
                retried = await self._drive_record_attempt(
                    record=record,
                    tenant=tenant,
                    operator=operator,
                    publish_id=publish_id,
                    failure_reason=str(e),
                )
                if retried:
                    logger.warning(
                        f"[restart_batch] retrying device {device_record.device_uuid} "
                        f"after failure: {e}"
                    )
                    continue
                failed += 1
                logger.error(f"Failed to restart device {device_record.id}: {e}")

                try:
                    device_repo.update_status_by_device_uuid(
                        device_uuid=device_record.device_uuid,
                        tenant=tenant,
                        env=env,
                        status=DeviceStatus.FAILED.value,
                    )
                except Exception as rollback_err:
                    logger.error(
                        f"Failed to roll back status for device {device_record.id}: {rollback_err}"
                    )

                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.FAILED.value,
                    result_message=str(e)[:4000],
                    modifier=operator,
                )

        logger.info(
            f"[restart_batch] batch={batch.batch_index} complete: "
            f"processed={processed} failed={failed} publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0, processed_count=processed, failed_count=failed
        )

    async def _execute_scale_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        publish_type: str,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """Execute SCALE batch: SCALE_UP (create) or SCALE_DOWN (destroy)."""
        env = get_current_env()
        from secbaas.community.api.device_manage import DeviceStatus

        logger.info(f"Executing SCALE batch {batch.batch_index}: type={publish_type}")

        device_repo = self._device_repo
        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        if bot_record is None:
            bot_repo = self._bot_repo
            bot_record = bot_repo.get_by_id(
                publish_record.bot_id, tenant=tenant, env=env
            )
        if not bot_record:
            logger.error(f"Bot not found: {publish_record.bot_id}")
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=batch.batch_capacity,
                error_message=f"Bot not found: {publish_record.bot_id}",
            )

        if publish_type == PublishType.SCALE_UP.value:
            # Need template for device creation
            if not bot_record.template_uuid:
                logger.error(f"Bot has no template_uuid: {bot_record.id}")
                return BatchResult(
                    success=False,
                    processed_count=0,
                    failed_count=batch.batch_capacity,
                    error_message=f"Bot has no template_uuid: {bot_record.id}",
                )

            template = self._template_service.get_online_template_by_uuid(
                tenant, bot_record.template_uuid
            )
            if not template:
                logger.error(f"Template not found: {bot_record.template_uuid}")
                return BatchResult(
                    success=False,
                    processed_count=0,
                    failed_count=batch.batch_capacity,
                    error_message=f"Template not found: {bot_record.template_uuid}",
                )

        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        if not pending_records:
            logger.warning(
                f"[scale_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                f"publish_id={publish_id} bot_id={publish_record.bot_id} "
                f"type={publish_type}"
            )
            return BatchResult(
                success=False,
                processed_count=0,
                failed_count=0,
                error_message=f"No pending records found for batch {batch.batch_index}",
            )

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        processed = 0
        failed = 0

        if publish_type == PublishType.SCALE_UP.value:
            for record in pending_records:
                device = device_map.get(record.device_id) if record.device_id else None
                if not device:
                    logger.warning(
                        f"Skipping record {record.id}: device not found "
                        f"(device_id={record.device_id})"
                    )
                    continue

                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.PROCESSING.value,
                    modifier=operator,
                )

                try:
                    result = await self._device_service.start_device(
                        tenant=tenant,
                        device_uuid=device.device_uuid,
                        modifier=operator,
                        publish_id=publish_id,
                    )

                    if result.status == DeviceStatus.FAILED.value:
                        retried = await self._drive_record_attempt(
                            record=record,
                            tenant=tenant,
                            operator=operator,
                            publish_id=publish_id,
                            failure_reason=(result.err_msg or "Device start failed"),
                        )
                        if retried:
                            logger.warning(
                                f"[scale_batch] retrying device {device.device_uuid} "
                                f"after failure: {result.err_msg}"
                            )
                            continue
                        failed += 1
                        logger.error(
                            f"Device {device.device_uuid} start failed: "
                            f"{result.err_msg}"
                        )
                        record_repo.update_result(
                            record_id=record.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.FAILED.value,
                            result_message=(result.err_msg or "Device start failed")[
                                :4000
                            ],
                            modifier=operator,
                        )
                    elif result.status == DeviceStatus.PENDING.value:
                        logger.info(
                            f"Device {device.device_uuid} start hook dispatched async"
                        )
                    else:
                        processed += 1
                        record_repo.update_result(
                            record_id=record.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.SUCCESS.value,
                            result_message="Device scaled up successfully",
                            modifier=operator,
                        )

                except Exception as e:
                    retried = await self._drive_record_attempt(
                        record=record,
                        tenant=tenant,
                        operator=operator,
                        publish_id=publish_id,
                        failure_reason=str(e),
                    )
                    if retried:
                        logger.warning(
                            f"[scale_batch] retrying device {device.device_uuid} "
                            f"after exception: {e}"
                        )
                        continue
                    failed += 1
                    logger.error(f"Failed to start device for scale up: {e}")
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.FAILED.value,
                        result_message=str(e)[:4000],
                        modifier=operator,
                    )

        else:  # SCALE_DOWN
            for record in pending_records:
                device_record = (
                    device_map.get(record.device_id) if record.device_id else None
                )
                if not device_record:
                    logger.warning(
                        f"Skipping record {record.id}: device not found "
                        f"(device_id={record.device_id})"
                    )
                    continue

                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.PROCESSING.value,
                    modifier=operator,
                )
                try:
                    device_repo.update_status_by_device_uuid(
                        device_uuid=device_record.device_uuid,
                        tenant=tenant,
                        env=env,
                        status=DeviceStatus.UPDATING.value,
                    )

                    logger.info(
                        f"[scale_batch] Calling destroy_device_by_uuid for device "
                        f"id={device_record.id} uuid={device_record.device_uuid} "
                        f"provider_id={device_record.provider_device_id}"
                    )
                    destroy_response = (
                        await self._device_service.destroy_device_by_uuid(
                            tenant=tenant,
                            device_uuid=device_record.device_uuid,
                            modifier=operator,
                        )
                    )

                    if destroy_response.success:
                        processed += 1

                        rel_repo = self._rel_repo
                        rel_records = rel_repo.list_by_bot_id(
                            bot_id=publish_record.bot_id,
                            tenant=tenant,
                            env=env,
                        )
                        for rel in rel_records:
                            if rel.device_uuid == device_record.device_uuid:
                                rel_repo.soft_delete(
                                    rel_id=rel.id,
                                    tenant=tenant,
                                    env=env,
                                    modifier=operator,
                                )

                        if destroy_response.error_message:
                            logger.warning(
                                f"Device destroyed with warnings: {destroy_response.error_message}"
                            )

                        hook_msg = None
                        if destroy_response.hook_result:
                            hook_msg = serialize_hook_result(
                                exit_code=destroy_response.hook_result.exit_code,
                                stdout=destroy_response.hook_result.stdout,
                                stderr=destroy_response.hook_result.stderr,
                                message="Device scaled down successfully",
                            )
                        record_repo.update_result(
                            record_id=record.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.SUCCESS.value,
                            result_message=hook_msg
                            or "Device scaled down successfully",
                            modifier=operator,
                        )
                    else:
                        failed += 1
                        error_msg = (
                            destroy_response.error_message
                            or "Unknown destruction error"
                        )
                        hook_msg = None
                        if destroy_response.hook_result:
                            hook_msg = serialize_hook_result(
                                exit_code=destroy_response.hook_result.exit_code,
                                stdout=destroy_response.hook_result.stdout,
                                stderr=destroy_response.hook_result.stderr,
                                message=f"Device destruction failed: {error_msg}",
                            )
                        record_repo.update_result(
                            record_id=record.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.FAILED.value,
                            result_message=hook_msg
                            or f"Device destruction failed: {error_msg}",
                            modifier=operator,
                        )

                except Exception as e:
                    failed += 1
                    logger.error(f"Failed to destroy device {device_record.id}: {e}")
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.FAILED.value,
                        result_message=str(e)[:4000],
                        modifier=operator,
                    )

        logger.info(
            f"[scale_batch] batch={batch.batch_index} complete: "
            f"type={publish_type} processed={processed} failed={failed} "
            f"publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0, processed_count=processed, failed_count=failed
        )

    async def _execute_destroy_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        drain_timeout: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        """Execute DESTROY batch: drain and destroy devices, cleanup after all batches.

        Per D-03: Standard graceful drain with UPDATING status
        Per D-04: Soft delete bot and devices after destruction
        Per D-06: Record DESTROY events for each device
        """
        env = get_current_env()
        from secbaas.community.api.device_manage import DeviceStatus

        logger.info(
            f"[destroy_batch] publish_id={publish_id} batch={batch.batch_index}/{batch.batch_capacity}"
        )

        device_repo = self._device_repo
        rel_repo = self._rel_repo
        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        if not pending_records:
            logger.warning(
                f"[destroy_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                f"publish_id={publish_id} bot_id={publish_record.bot_id}"
            )
            return BatchResult(
                success=True,
                processed_count=0,
                failed_count=0,
            )

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        processed = 0
        failed = 0

        for record in pending_records:
            device_record = (
                device_map.get(record.device_id) if record.device_id else None
            )
            if not device_record:
                logger.warning(
                    f"Skipping record {record.id}: device not found "
                    f"(device_id={record.device_id})"
                )
                continue

            record_repo.update_result(
                record_id=record.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PROCESSING.value,
                modifier=operator,
            )
            try:
                # Step 1: Set UPDATING status (per D-03)
                logger.info(f"Setting device {device_record.id} to UPDATING")
                device_repo.update_status_by_device_uuid(
                    device_uuid=device_record.device_uuid,
                    tenant=tenant,
                    env=env,
                    status=DeviceStatus.UPDATING.value,
                )

                # Step 2: Drain sessions (per D-03)
                drain_result = await self._drain_device(
                    tenant=tenant,
                    device_id=device_record.id,
                    timeout_seconds=drain_timeout,
                )

                if not drain_result.success:
                    logger.warning(
                        f"Device {device_record.id} drain timed out with "
                        f"{drain_result.sessions_remaining} sessions remaining"
                    )

                # Step 3: Destroy device (per D-04, DeviceService handles soft delete)
                logger.info(
                    f"[destroy_batch] Destroying device id={device_record.id} "
                    f"uuid={device_record.device_uuid} "
                    f"provider_id={device_record.provider_device_id}"
                )
                destroy_response = await self._device_service.destroy_device_by_uuid(
                    tenant=tenant,
                    device_uuid=device_record.device_uuid,
                    modifier=operator,
                    allow_residue_success=True,
                )

                if not destroy_response.success:
                    error_msg = (
                        destroy_response.error_message or "Unknown destruction error"
                    )
                    logger.error(
                        f"Device {device_record.id} destruction failed: {error_msg}"
                    )
                    failed += 1

                    # Phase 2b: Update record to FAILED
                    hook_msg = None
                    if destroy_response.hook_result:
                        hook_msg = serialize_hook_result(
                            exit_code=destroy_response.hook_result.exit_code,
                            stdout=destroy_response.hook_result.stdout,
                            stderr=destroy_response.hook_result.stderr,
                            message=f"Device destruction failed: {error_msg}",
                        )
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.FAILED.value,
                        result_message=hook_msg
                        or f"Device destruction failed: {error_msg}",
                        modifier=operator,
                    )
                    continue

                if destroy_response.error_message:
                    logger.warning(
                        f"Device {device_record.id} destroyed with warnings: {destroy_response.error_message}"
                    )

                processed += 1

                rel_records = rel_repo.list_by_bot_id(
                    bot_id=publish_record.bot_id, tenant=tenant, env=env
                )
                for rel in rel_records:
                    if rel.device_uuid == device_record.device_uuid:
                        rel_repo.soft_delete(
                            rel_id=rel.id, tenant=tenant, env=env, modifier=operator
                        )
                        logger.info(
                            f"Soft-deleted relationship {rel.id} for device {device_record.id}"
                        )
                        break

                hook_msg = None
                if destroy_response.hook_result:
                    hook_msg = serialize_hook_result(
                        exit_code=destroy_response.hook_result.exit_code,
                        stdout=destroy_response.hook_result.stdout,
                        stderr=destroy_response.hook_result.stderr,
                        message="Device destroyed successfully",
                    )
                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.SUCCESS.value,
                    result_message=hook_msg or "Device destroyed successfully",
                    modifier=operator,
                )

            except Exception as e:
                failed += 1
                logger.error(f"Failed to destroy device {device_record.id}: {e}")

                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.FAILED.value,
                    result_message=str(e)[:4000],
                    modifier=operator,
                )

        logger.info(
            f"[destroy_batch] batch={batch.batch_index} complete: "
            f"processed={processed} failed={failed} publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0,
            processed_count=processed,
            failed_count=failed,
            error_message=None
            if failed == 0
            else f"{failed} devices failed to destroy",
        )

    async def _execute_stop_batch(
        self,
        tenant: str,
        publish_id: int,
        batch: Any,
        drain_timeout: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> BatchResult:
        env = get_current_env()

        logger.info(
            f"[stop_batch] publish_id={publish_id} batch={batch.batch_index}/{batch.batch_capacity}"
        )

        device_repo = self._device_repo
        if publish_record is None:
            publish_repo = self._publish_repo
            publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        record_repo = self._publish_record_repo

        pending_records = record_repo.list_by_publish_id_and_batch_id(
            publish_id, batch.id, tenant, env, status=PublishRecordResult.PENDING.value
        )

        if not pending_records:
            logger.warning(
                f"[stop_batch] NO_PENDING_RECORDS: batch={batch.batch_index} "
                f"publish_id={publish_id} bot_id={publish_record.bot_id}"
            )
            return BatchResult(
                success=True,
                processed_count=0,
                failed_count=0,
            )

        device_ids = [r.device_id for r in pending_records if r.device_id]
        device_map = (
            device_repo.get_by_ids(device_ids, tenant, env) if device_ids else {}
        )

        processed = 0
        failed = 0

        for record in pending_records:
            device_record = (
                device_map.get(record.device_id) if record.device_id else None
            )
            if not device_record:
                logger.warning(
                    f"Skipping record {record.id}: device not found "
                    f"(device_id={record.device_id})"
                )
                continue

            record_repo.update_result(
                record_id=record.id,
                tenant=tenant,
                env=env,
                result_status=PublishRecordResult.PROCESSING.value,
                modifier=operator,
            )
            try:
                stop_response = await self._device_service.stop_device_by_uuid(
                    tenant=tenant,
                    device_uuid=device_record.device_uuid,
                    modifier=operator,
                )

                if not stop_response.success:
                    error_msg = stop_response.error_message or "Unknown stop error"
                    logger.error(f"Device {device_record.id} stop failed: {error_msg}")
                    failed += 1

                    hook_msg = None
                    if stop_response.hook_result:
                        hook_msg = serialize_hook_result(
                            exit_code=stop_response.hook_result.exit_code,
                            stdout=stop_response.hook_result.stdout,
                            stderr=stop_response.hook_result.stderr,
                            message="Device stop failed",
                        )
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.FAILED.value,
                        result_message=hook_msg,
                        modifier=operator,
                    )
                else:
                    processed += 1

                    hook_msg = None
                    if stop_response.hook_result:
                        hook_msg = serialize_hook_result(
                            exit_code=stop_response.hook_result.exit_code,
                            stdout=stop_response.hook_result.stdout,
                            stderr=stop_response.hook_result.stderr,
                            message="Device stopped successfully",
                        )
                    record_repo.update_result(
                        record_id=record.id,
                        tenant=tenant,
                        env=env,
                        result_status=PublishRecordResult.SUCCESS.value,
                        result_message=hook_msg,
                        modifier=operator,
                    )
                    logger.info(
                        f"Device {device_record.id} stopped successfully "
                        f"(record preserved for restart)"
                    )

            except Exception as e:
                failed += 1
                logger.error(f"Error stopping device {device_record.id}: {e}")
                record_repo.update_result(
                    record_id=record.id,
                    tenant=tenant,
                    env=env,
                    result_status=PublishRecordResult.FAILED.value,
                    result_message=str(e)[:500],
                    modifier=operator,
                )

        logger.info(
            f"[stop_batch] done: processed={processed} failed={failed} "
            f"publish_id={publish_id}"
        )
        return BatchResult(
            success=failed == 0,
            processed_count=processed,
            failed_count=failed,
        )

    async def _drain_device(
        self,
        tenant: str,
        device_id: int,
        timeout_seconds: int,
        check_interval: float = 1.0,
    ) -> DrainResult:
        """
        Wait for device sessions to complete (graceful drain).

        Per D-03: Exclude device from load balancing before drain
        Per D-04: Timeout after specified seconds (default 30s)
        Per D-09: No session migration - existing sessions complete or timeout

        Args:
            tenant: Tenant name for isolation
            device_id: Device to drain
            timeout_seconds: Maximum time to wait (default 30s)
            check_interval: Seconds between session checks

        Returns:
            DrainResult with success flag and session count at completion
        """
        start_time = datetime.now()
        check_count = 0

        logger.info(f"[drain_device] device={device_id}, timeout={timeout_seconds}s")

        # In mock mode, skip drain wait entirely
        if is_paas_mock_mode():
            logger.info(
                f"[drain_device] mock mode: skipping drain for device={device_id}"
            )
            return DrainResult(
                success=True,
                sessions_remaining=0,
                duration_seconds=0,
                timeout_reached=False,
            )

        while True:
            # Check for active sessions on this device
            active_sessions = await self._get_active_sessions(
                tenant=tenant, device_id=device_id
            )

            if active_sessions == 0:
                duration = (datetime.now() - start_time).total_seconds()
                logger.info(
                    f"Device {device_id} drained after {check_count} checks, "
                    f"duration={duration:.1f}s"
                )
                return DrainResult(
                    success=True,
                    sessions_remaining=0,
                    duration_seconds=duration,
                    timeout_reached=False,
                )

            # Check timeout
            elapsed = (datetime.now() - start_time).total_seconds()
            if elapsed >= timeout_seconds:
                logger.warning(
                    f"Device {device_id} drain timeout after {elapsed:.1f}s, "
                    f"{active_sessions} sessions still active"
                )
                return DrainResult(
                    success=False,
                    sessions_remaining=active_sessions,
                    duration_seconds=elapsed,
                    timeout_reached=True,
                )

            check_count += 1
            await asyncio.sleep(check_interval)

    async def _get_active_sessions(self, tenant: str, device_id: int) -> int:
        """Get count of active sessions (PENDING, RUNNING) on a device.

        Queries the bot session repository for sessions in PENDING or RUNNING
        status associated with the given device.

        Args:
            tenant: Tenant name for multi-tenant isolation
            device_id: Device internal ID (used to look up device_uuid)

        Returns:
            Count of active sessions, or 0 on error (graceful degradation)
        """
        try:
            # Import here to avoid circular imports
            env = get_current_env()

            # Look up device to get device_uuid (session table stores device_uuid, not device_id)
            device_repo = self._device_repo
            device = device_repo.get_by_id(device_id, tenant=tenant, env=env)

            if device is None:
                logger.warning(
                    f"[get_active_sessions] Device {device_id} not found, "
                    "assuming no active sessions"
                )
                return 0

            # Count active sessions by device_uuid
            session_repo = self._session_repo
            count = session_repo.count_active_sessions_by_device(
                device_uuid=device.device_uuid, tenant=tenant
            )

            logger.info(
                f"[get_active_sessions] device_id={device_id}, "
                f"device_uuid={device.device_uuid}, active_sessions={count}"
            )
            return count

        except Exception as e:
            logger.warning(
                f"[get_active_sessions] Error querying sessions for device {device_id}: {e}"
            )
            # Graceful degradation: return 0 to allow drain to proceed
            # This matches the original placeholder behavior on error
            return 0

    async def handle_device_callback(
        self,
        callback: DeviceCallbackRequest,
    ) -> dict[str, str]:
        """Handle start hook callback from async workers or external systems.

        Drives the state update chain:
        device → publish_record → batch → publish → bot → stage advancement

        Only processes event_type="start" callbacks.
        Idempotent: ignores callbacks for records not in PROCESSING status.
        """
        from secbaas.community.api.device_manage import DeviceStatus
        from secbaas.community.api.publish_manage import (
            PublishNotFoundError,
        )

        env = get_current_env()
        tenant_env = env  # callback uses default env

        logger.info(
            f"[device_callback] device_uuid={callback.device_uuid} "
            f"publish_id={callback.publish_id} event_type={callback.event_type} "
            f"result_status={callback.result_status} tenant={callback.tenant}"
        )

        # Only process start callbacks
        if callback.event_type != "start":
            logger.info(
                f"Ignoring non-start callback: event_type={callback.event_type}"
            )
            return {"status": "ignored", "reason": "only start callbacks processed"}

        # Normalize result_status
        normalized_status = callback.result_status.upper()
        if normalized_status not in ("SUCCESS", "FAILED"):
            return {
                "status": "rejected",
                "reason": f"invalid result_status: {callback.result_status}",
            }

        # Tenant is required in callback request body
        tenant = callback.tenant

        # Find device by UUID with resolved tenant
        device_repo = self._device_repo
        device = device_repo.get_by_device_uuid(
            device_uuid=callback.device_uuid,
            tenant=tenant,
            env=tenant_env,
            status=None,
        )
        if not device:
            raise PublishNotFoundError(f"Device not found: {callback.device_uuid}")

        # Find PROCESSING publish_record by device_id + publish_id
        record_repo = self._publish_record_repo
        publish_record = record_repo.get_processing_record_by_device_and_publish(
            device_id=device.id,
            publish_id=callback.publish_id,
            tenant=tenant,
            env=tenant_env,
        )

        if (
            not publish_record
            or publish_record.result_status != PublishRecordResult.PROCESSING.value
        ):
            # No PROCESSING record for this publish — already processed or not found
            logger.info(
                f"No PROCESSING publish_record for device={callback.device_uuid}, "
                f"publish_id={callback.publish_id} — callback ignored (idempotent)"
            )
            return {"status": "ignored", "reason": "no PROCESSING record found"}

        # Update device status
        if normalized_status == "SUCCESS":
            device_repo.update_device(
                device_id=device.id,
                tenant=tenant,
                env=tenant_env,
                modifier="callback",
                status=DeviceStatus.ACTIVE.value,
            )
            logger.info(f"Device {callback.device_uuid} set to ACTIVE via callback")
        else:
            err_msg = callback.stderr or "Start hook failed"
            device_repo.update_device(
                device_id=device.id,
                tenant=tenant,
                env=tenant_env,
                modifier="callback",
                status=DeviceStatus.FAILED.value,
                err_msg=err_msg,
            )
            logger.info(f"Device {callback.device_uuid} set to FAILED via callback")

            retried = await self._drive_record_attempt(
                record=publish_record,
                tenant=tenant,
                operator="callback",
                publish_id=callback.publish_id,
                failure_reason=err_msg,
            )
            if retried:
                logger.warning(
                    f"[device_callback] retrying device {callback.device_uuid} "
                    f"after hook failure: {err_msg}"
                )
                return {"status": "retrying"}

        # Update publish_record with serialized hook result (optimistic lock)
        result_message = serialize_hook_result(
            exit_code=callback.exit_code,
            stdout=callback.stdout,
            stderr=callback.stderr,
            message="Hook succeeded"
            if normalized_status == "SUCCESS"
            else "Hook failed",
        )
        updated = record_repo.update_result_if_processing(
            record_id=publish_record.id,
            tenant=tenant,
            env=tenant_env,
            result_status=(
                PublishRecordResult.SUCCESS.value
                if normalized_status == "SUCCESS"
                else PublishRecordResult.FAILED.value
            ),
            result_message=result_message,
            modifier="callback",
        )
        if not updated:
            # Concurrent callback already processed this record
            logger.info(
                f"Publish record {publish_record.id} already processed "
                f"— concurrent callback ignored"
            )
            return {"status": "ignored", "reason": "concurrent callback"}

        # Check batch completion and advance state chain
        batch_id = publish_record.batch_id
        if batch_id is None:
            logger.warning(
                f"Publish record {publish_record.id} has no batch_id, "
                f"skipping batch completion check"
            )
            return {"status": "processed", "warning": "no batch_id"}
        await self._check_batch_completion(
            tenant=tenant,
            batch_id=batch_id,
            publish_id=callback.publish_id,
        )
        # A retried device reports success here, not through the orchestrator's
        # inline path, so the inbound path must reconcile too — otherwise the
        # device ends up SUCCESS while the publish stays FAILED.
        await self._reconcile_failed_stage(
            tenant=tenant,
            publish_id=callback.publish_id,
            operator="callback",
        )

        return {"status": "processed"}

    async def _check_batch_completion(
        self,
        tenant: str,
        batch_id: int,
        publish_id: int,
    ) -> None:
        """Check if all publish_records in a batch have final results.

        If batch is complete, update batch status and check stage advancement.
        Called both from callback handler and inline after no-hook fast path.
        """
        env = get_current_env()
        record_repo = self._publish_record_repo
        batch_repo = self._publish_batch_repo

        # Check if all records in the batch have final results
        counts = record_repo.count_records_by_batch_id(batch_id, tenant, env)
        processing_count = counts.get("PROCESSING", 0)

        if processing_count > 0:
            # Batch not yet complete — still waiting for callbacks
            return

        # Determine batch result.
        #
        # Only FAILED blocks a batch: a SKIPPED record means an operator has
        # explicitly accepted that device's failure, so the batch may complete
        # and let the publish continue. The device itself stays FAILED.
        failed_count = counts.get(PublishRecordResult.FAILED.value, 0)
        batch_status = (
            BatchStatus.FAILED.value
            if failed_count > 0
            else BatchStatus.COMPLETED.value
        )

        # Update batch status
        batch = batch_repo.get_by_id(batch_id, tenant, env)
        if batch and batch.status != batch_status:
            batch_repo.update_status(
                batch_id=batch_id,
                tenant=tenant,
                env=env,
                status=batch_status,
                modifier="callback",
            )
            logger.info(f"Batch {batch_id} → {batch_status}")

        # ChangeFlow batch-result hook (observe-only, non-blocking).
        # Reports the per-batch outcome + per-device states once the batch
        # reaches a terminal status. Skips itself when no cf.change_id exists.
        if batch:
            await self._fire_on_batch_result(
                tenant=tenant,
                env=env,
                publish_id=publish_id,
                batch=batch,
                batch_status=batch_status,
                counts=counts,
            )

        # Check stage advancement
        if batch:
            await self._check_stage_advancement(
                tenant=tenant,
                publish_id=publish_id,
                current_stage=batch.stage,
                stage_failed=(batch_status == BatchStatus.FAILED.value),
            )

    async def _check_stage_advancement(
        self,
        tenant: str,
        publish_id: int,
        current_stage: str,
        stage_failed: bool,
    ) -> None:
        """Check if all batches in the current stage are complete and advance."""
        from secbaas.community.api.bot_manage import BotStatus

        env = get_current_env()
        batch_repo = self._publish_batch_repo
        publish_repo = self._publish_repo
        bot_repo = self._bot_repo

        publish_record = publish_repo.get_by_id(publish_id, tenant, env)
        if not publish_record:
            logger.warning(
                f"[check_stage_advancement] publish_id={publish_id} "
                f"not found, stage={current_stage}, stage_failed={stage_failed}"
            )
            return

        logger.info(
            f"[check_stage_advancement] publish_id={publish_id} "
            f"pub_status={publish_record.status} stage={current_stage} "
            f"stage_failed={stage_failed} pub_type={publish_record.publish_type}"
        )

        if stage_failed:
            # Publish failed. Remember the pre-failure status so a later
            # reconcile (after the real failure is recovered) knows where to
            # return the publish to.
            self._record_failed_from_status(tenant=tenant, publish_id=publish_id)
            publish_repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=PublishStatus.FAILED.value,
                modifier="callback",
            )

            # Clean up pre-created PENDING publish records that were never
            # processed (batches after the failed one never executed)
            try:
                from secbaas.community.api.publish_manage import PublishRecordResult

                record_repo = self._publish_record_repo
                batches = batch_repo.list_by_publish_id(publish_id, tenant, env)
                for b in batches:
                    pending_records = record_repo.list_by_publish_id_and_batch_id(
                        publish_id,
                        b.id,
                        tenant,
                        env,
                        status=PublishRecordResult.PENDING.value,
                    )
                    for rec in pending_records:
                        record_repo.update_result(
                            record_id=rec.id,
                            tenant=tenant,
                            env=env,
                            result_status=PublishRecordResult.FAILED.value,
                            result_message=(
                                "Publish marked as FAILED before this record "
                                "could be processed"
                            ),
                            modifier="callback",
                        )
                        # Durable marker so reconcile can tell "never ran" apart
                        # from "ran and failed" without parsing the message.
                        self._mark_stage_cleanup_record(rec, tenant=tenant)
            except Exception as cleanup_err:
                logger.warning(
                    f"[check_stage_advancement] Failed to cleanup PENDING records "
                    f"for publish_id={publish_id}: {cleanup_err}"
                )

            # If CREATE type and bot is PENDING, set bot to FAILED
            from secbaas.community.api.device_manage import DeviceStatus

            if publish_record.publish_type == PublishType.CREATE.value:
                bot = bot_repo.get_by_id(publish_record.bot_id, tenant, env)
                if bot and bot.status == BotStatus.PENDING.value:
                    bot_repo.update_status(
                        bot_id=publish_record.bot_id,
                        tenant=tenant,
                        env=env,
                        status=BotStatus.FAILED,
                        modifier="callback",
                    )
            elif publish_record.publish_type == PublishType.STOP.value:
                bot_record = bot_repo.get_by_id(publish_record.bot_id, tenant, env)
                if bot_record:
                    bot_repo.update_status(
                        bot_id=bot_record.id,
                        tenant=tenant,
                        env=env,
                        status=BotStatus.ACTIVE.value,
                        modifier="callback",
                    )
            elif publish_record.publish_type == PublishType.DESTROY.value:
                bot = bot_repo.get_by_id(publish_record.bot_id, tenant, env)
                if bot:
                    logger.warning(
                        f"[destroy_failed_cleanup] bot_id={bot.id} "
                        f"releasing despite DESTROY publish failure publish_id={publish_id}"
                    )
                    bot_repo.complete_destroy(
                        bot_id=bot.id,
                        tenant=tenant,
                        env=env,
                        modifier="callback",
                    )
                    device_repo = self._device_repo
                    devices = device_repo.list_by_bot_id(
                        bot_id=bot.id, tenant=tenant, env=env
                    )
                    for device in devices:
                        try:
                            device_repo.update_status_by_device_uuid(
                                device_uuid=device.device_uuid,
                                tenant=tenant,
                                env=env,
                                status=DeviceStatus.RELEASED.value,
                            )
                            device_repo.soft_delete_by_device_uuid(
                                device_uuid=device.device_uuid,
                                tenant=tenant,
                                env=env,
                                modifier="callback",
                            )
                        except Exception as e:
                            logger.warning(
                                f"[destroy_failed_cleanup] device={device.device_uuid} "
                                f"cleanup failed: {e}"
                            )
            # If UPDATE type, clean up orphaned PENDING clone to free UK slot
            elif publish_record.publish_type == PublishType.UPDATE.value:
                self._cleanup_pending_clone_on_update_failure(
                    tenant=tenant,
                    publish_id=publish_id,
                    operator="callback",
                )
            logger.info(f"Publish {publish_id} → FAILED")
            await self._fire_on_publish_terminal(
                tenant=tenant,
                env=env,
                publish_id=publish_id,
                status=PublishStatus.FAILED.value,
                reason="stage callback reported failure",
                operator="callback",
                publish_record=publish_record,
            )
            # A DESTROY queued behind this publish can proceed now.
            await self._dispatch_publishes_waiting_on(
                tenant, env, publish_id, "callback"
            )
            return

        # Check if all batches in the current stage are complete.
        # An empty stage means a retry reopened every batch of it; there is
        # nothing to advance past, and `all()` over an empty list would wrongly
        # report completion and skip a stage that never dispatched.
        batches = batch_repo.list_by_publish_id(publish_id, tenant, env)
        stage_batches = [b for b in batches if b.stage == current_stage]
        if not stage_batches:
            logger.info(
                f"[check_stage_advancement] publish_id={publish_id} stage="
                f"{current_stage} has no batches left, not advancing"
            )
            return
        all_complete = all(
            b.status in (BatchStatus.COMPLETED.value, BatchStatus.FAILED.value)
            for b in stage_batches
        )

        if not all_complete:
            return

        # All batches in stage completed successfully — check for next stage
        await self._advance_after_stage(
            tenant=tenant,
            publish_id=publish_id,
            modifier="callback",
        )

    async def _advance_after_stage(
        self,
        *,
        tenant: str,
        publish_id: int,
        modifier: str,
    ) -> None:
        """Move a publish past a fully-completed stage.

        Shared by the normal callback-driven path and the reconcile path so both
        honour approval gates, cooldowns, auto-compaction and auto-completion
        identically.
        """
        env = get_current_env()
        publish_repo = self._publish_repo
        batch_repo = self._publish_batch_repo
        publish_record = publish_repo.get_by_id(publish_id, tenant, env)
        if publish_record is None:
            return
        extra_config = _extra_config_to_publish_config(publish_record.extra_config)

        # Use DB-backed batch query instead of static stage_order to handle
        # auto-compacted pipelines (e.g., 1-device → PROD_FIRST_BATCH only)
        next_pending_stage, next_pending_batches = self._get_pending_batches(
            tenant, publish_id
        )

        if next_pending_stage and next_pending_batches:
            # More stages exist in DB — check pause_for_approval
            stage_config = None
            if extra_config:
                stage_config = extra_config.stages.get(next_pending_stage)

            auto_approve = extra_config and extra_config.auto_approve
            if stage_config and stage_config.pause_for_approval and not auto_approve:
                publish_repo.update_status(
                    publish_id=publish_id,
                    tenant=tenant,
                    env=env,
                    status=PublishStatus.APPROVING.value,
                    modifier=modifier,
                )
                logger.info(
                    f"Publish {publish_id} → APPROVING (next stage: {next_pending_stage})"
                )
            else:
                if stage_config and stage_config.pause_for_approval and auto_approve:
                    logger.info(
                        f"Publish {publish_id} auto_approve=True, "
                        f"skipping APPROVING, auto-executing next stage: "
                        f"{next_pending_stage}"
                    )
                # Auto-execute next stage
                cooldown = stage_config.cooldown_seconds if stage_config else 0
                publish_repo.update_status(
                    publish_id=publish_id,
                    tenant=tenant,
                    env=env,
                    status=PublishStatus.ACTIVE.value,
                    modifier=modifier,
                )
                if cooldown > 0:
                    if is_paas_mock_mode():
                        cooldown = min(cooldown, 1)
                    await asyncio.sleep(cooldown)

                # Check if next stage has actual devices to process.
                # Auto-compacted pipelines may leave empty PENDING batches
                # (e.g., 1-device RESTART with PROD_OTHER_BATCH capacity=0).
                # Empty batches get completed directly to avoid calling
                # execute_stage from callback threads (DB pooling issues).
                all_empty = all(b.batch_capacity == 0 for b in next_pending_batches)
                if all_empty:
                    for b in next_pending_batches:
                        batch_repo.update_status(
                            batch_id=b.id,
                            tenant=tenant,
                            env=env,
                            status=BatchStatus.COMPLETED.value,
                            modifier="callback",
                        )
                    # Recursively advance to check for more stages
                    await self._check_stage_advancement(
                        tenant=tenant,
                        publish_id=publish_id,
                        current_stage=next_pending_stage,
                        stage_failed=False,
                    )
                else:
                    await self.execute_stage(
                        tenant=tenant,
                        publish_id=publish_id,
                        operator="callback",
                    )
        else:
            # All stages complete (no more pending batches in DB)
            if extra_config and extra_config.auto_complete:
                await self.complete_publish(
                    tenant=tenant,
                    publish_id=publish_id,
                    operator="callback",
                )
            else:
                logger.info(
                    f"Publish {publish_id}: all stages complete, auto_complete=False"
                )

    def _record_failed_from_status(self, *, tenant: str, publish_id: int) -> None:
        """Persist the publish status that preceded a stage failure.

        Reconcile needs to know where to return the publish to once the real
        failure is recovered. Best effort: a missing marker only downgrades the
        restore target to ACTIVE.
        """
        env = get_current_env()
        try:
            publish = self._publish_repo.get_by_id(publish_id, tenant, env)
            if publish is None:
                return
            raw = getattr(publish, "extra_config", None)
            config = dict(raw) if isinstance(raw, dict) else {}
            if config.get("failed_from_status"):
                return
            config["failed_from_status"] = publish.status
            self._publish_repo.update_publish(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                extra_config=config,
                modifier="callback",
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                f"[reconcile] failed to record pre-failure status for "
                f"publish_id={publish_id}: {exc}"
            )

    def _mark_stage_cleanup_record(self, record: object, *, tenant: str) -> None:
        """Tag a never-executed record with ``cleanup_reason`` in extra_config."""
        env = get_current_env()
        record_id = getattr(record, "id", None)
        if record_id is None:
            return
        try:
            raw = getattr(record, "extra_config", None)
            config = dict(raw) if isinstance(raw, dict) else {}
            config["cleanup_reason"] = "stage_failed"
            self._publish_record_repo.update_extra_config(
                record_id=record_id,
                tenant=tenant,
                env=env,
                extra_config=config,
                modifier="callback",
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning(
                f"[reconcile] failed to tag cleanup record {record_id}: {exc}"
            )

    def _stage_failures_recovered(self, *, tenant: str, publish_id: int) -> bool:
        """Whether every real failure of a publish's stages has been recovered.

        A PENDING batch is outstanding work, not a failure: it has never been
        dispatched, so it must not keep the publish failed. Records that merely
        inherited their stage's failure never ran either, so they must not
        count. A cleanup record sitting in an already-COMPLETED batch, on the
        other hand, means the retry never re-ran it and the stage is genuinely
        still short of a device.

        At least one COMPLETED batch is required so a publish whose batches were
        all reset cannot be reconciled on no evidence of progress.
        """
        env = get_current_env()
        batches = self._publish_batch_repo.list_by_publish_id(publish_id, tenant, env)
        if not batches:
            return False

        allowed = {BatchStatus.COMPLETED.value, BatchStatus.PENDING.value}
        if any(b.status not in allowed for b in batches):
            return False
        if not any(b.status == BatchStatus.COMPLETED.value for b in batches):
            return False

        pending_batch_ids = {
            b.id for b in batches if b.status == BatchStatus.PENDING.value
        }
        records = self._publish_record_repo.list_by_publish_id(publish_id, tenant, env)
        for record in records:
            if record.result_status != PublishRecordResult.FAILED.value:
                continue
            if not is_cleanup_record(record):
                return False
            if record.batch_id not in pending_batch_ids:
                return False
        return True

    @staticmethod
    def _resolve_reconcile_target(config: dict) -> str:
        """Status to restore after a failure was recovered.

        Falls back to ACTIVE when the recorded pre-failure status is missing or
        is itself terminal.
        """
        restore_to = config.get("failed_from_status") or PublishStatus.ACTIVE.value
        terminal = (
            PublishStatus.FAILED.value,
            PublishStatus.SUCCESS.value,
            PublishStatus.REVOKED.value,
            PublishStatus.REJECTED.value,
        )
        return PublishStatus.ACTIVE.value if restore_to in terminal else restore_to

    async def _reconcile_failed_stage(
        self, *, tenant: str, publish_id: int, operator: str
    ) -> None:
        """Revive a FAILED publish once its real failures have all been recovered.

        See :meth:`_stage_failures_recovered` for the recoverability rule and
        :meth:`_resolve_reconcile_target` for where the publish returns to.
        """
        env = get_current_env()
        try:
            publish = self._publish_repo.get_by_id(publish_id, tenant, env)
            if publish is None or publish.status != PublishStatus.FAILED.value:
                return
            if not self._stage_failures_recovered(tenant=tenant, publish_id=publish_id):
                return

            raw = getattr(publish, "extra_config", None)
            config = raw if isinstance(raw, dict) else {}
            restore_to = self._resolve_reconcile_target(config)

            # Remove the marker so a future failure records a fresh value.
            updated_config = {
                k: v for k, v in config.items() if k != "failed_from_status"
            }
            self._publish_repo.update_publish(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                extra_config=updated_config,
                modifier=operator,
            )
            won = self._publish_repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=restore_to,
                modifier=operator,
                expected_status=PublishStatus.FAILED.value,
            )
            if not won:
                logger.info(
                    f"[reconcile] publish_id={publish_id} already reconciled by "
                    f"another caller"
                )
                return
            logger.warning(
                f"[reconcile] publish_id={publish_id} FAILED -> {restore_to}: "
                f"all stage failures recovered"
            )
            if not self._reclaim_pending_clone(
                tenant=tenant,
                publish_id=publish_id,
                operator=operator,
            ):
                # The clone this publish will promote is gone or the slot was
                # taken. Advancing would transfer relationships onto a
                # tombstone, so stop here: the publish is ACTIVE again and the
                # operator can retry once the competing publish resolves.
                return
            # Stages that never ran still owe their devices: reopen them so the
            # pipeline does the remaining work instead of completing on
            # batches whose only records are cleanup failures.
            self._reopen_never_run_records(
                tenant=tenant,
                publish_id=publish_id,
                operator=operator,
            )
            await self._advance_after_stage(
                tenant=tenant,
                publish_id=publish_id,
                modifier=operator,
            )
        except Exception as exc:
            logger.exception(f"[reconcile] failed for publish_id={publish_id}: {exc}")

    def _transfer_and_complete(
        self,
        *,
        publish_id: int,
        tenant: str,
        env: str,
        operator: str,
        old_bot_id: int,
        new_bot_id: int,
        device_uuids: list[str],
        domain: str,
    ) -> None:
        """Switch generations and record SUCCESS in one transaction.

        The switch is the point of no return: once relationships have moved to
        the new generation, recording SUCCESS in a separate commit leaves a
        window where a crash produces a fully switched bot whose publish still
        reads ACTIVE. Both writes therefore happen inside the transfer's own
        repository transaction, which needs no cross-repository session
        plumbing: the bot repository owns the session and writes the publish
        row on the same one.
        """
        self._bot_repo.complete_update_transfer(
            old_bot_id=old_bot_id,
            new_bot_id=new_bot_id,
            device_uuids=device_uuids,
            domain=domain,
            tenant=tenant,
            env=env,
            modifier=operator,
            publish_id=publish_id,
        )

    def _reclaim_pending_clone(
        self, *, tenant: str, publish_id: int, operator: str
    ) -> bool:
        """Put a recovered UPDATE's released clone back on the live slot.

        Failure cleanup soft-deletes the PENDING clone so the unique key frees
        up for a later publish. If the publish then recovers, completion
        promotes *that same clone* — transferring relationships onto a tombstone
        and retiring the source would leave the bot reachable only by a
        tombstoned generation. Reclaim it before anything can advance.

        Returns True when the clone is live PENDING again, or when this publish
        has no clone to reclaim. Returns False when the slot was taken by a
        competing generation; the caller must not transfer relationships then.
        """
        env = get_current_env()
        publish = self._publish_repo.get_by_id(publish_id, tenant, env)
        if publish is None:
            return False
        target_bot_id = (publish.extra_config or {}).get("target_bot_id")
        if not isinstance(target_bot_id, int):
            return True

        reclaimed = self._bot_repo.reclaim_pending_clone(
            bot_id=target_bot_id,
            tenant=tenant,
            env=env,
            modifier=operator,
        )
        if reclaimed:
            logger.warning(
                f"[reconcile] publish_id={publish_id} reclaimed PENDING clone "
                f"{target_bot_id}"
            )
            return True

        logger.error(
            f"[reconcile] publish_id={publish_id} cannot reclaim PENDING clone "
            f"{target_bot_id}: slot occupied or clone no longer PENDING"
        )
        return False

    def _restore_bot_active(
        self,
        publish_record: PublishRecord,
        bot_record: Any,
        bot_repo: Any,
        tenant: str,
        env: str,
        operator: str,
    ) -> None:
        """Set the Bot ACTIVE after a successful publish, unless it moved on.

        A DESTROY accepted while this publish was still running stamps
        DESTROYING just before it executes, and a late ACTIVE here would erase
        that intent (the Bot would read ACTIVE while its sandbox is being torn
        down, or after the teardown row was already RELEASED).
        """
        if bot_record.status in (
            BotStatus.DESTROYING.value,
            BotStatus.RELEASED.value,
        ):
            logger.warning(
                f"Bot {publish_record.bot_id} left at status "
                f"{bot_record.status} after {publish_record.publish_type} "
                f"publish {publish_record.id}: not reverting it to ACTIVE"
            )
            return
        try:
            bot_repo.update_status(
                bot_id=publish_record.bot_id,
                tenant=tenant,
                env=env,
                status=BotStatus.ACTIVE,
                modifier=operator,
            )
            logger.info(f"Bot {publish_record.bot_id} status set to ACTIVE")
        except Exception:
            logger.exception(f"Failed to set bot {publish_record.bot_id} ACTIVE")

    async def complete_publish(
        self,
        tenant: str,
        publish_id: int,
        operator: str,
        publish_record: PublishRecord | None = None,
        bot_record: BotRecord | None = None,
    ) -> PublishResponse:
        """Mark publish as SUCCESS and increment version.

        Per D-05: Auto-increment version on successful completion.
        Per D-04: For DESTROY, mark bot as RELEASED with soft delete.

        This method is idempotent - if publish is already SUCCESS, returns early.

        For DESTROY publishes:
        - Bot transitions from DESTROYING to RELEASED status
        - Bot is soft-deleted (is_deleted = true)
        - If DESTROY publish fails or is rejected/revoked, bot stays in DESTROYING
        - Users should re-approve failed DESTROY publishes to retry destruction
        """
        env = get_current_env()
        logger.info(f"[complete_publish] publish_id={publish_id}, operator={operator}")

        if publish_record is None:
            publish_record, bot_record = self._get_publish_and_bot_record(
                tenant, publish_id
            )
        if publish_record is None:
            raise PublishNotFoundError(publish_id)

        # Idempotent: return early if already completed
        if publish_record.status == PublishStatus.SUCCESS.value:
            logger.info(
                f"[complete_publish] publish_id={publish_id} already completed, "
                f"returning current state"
            )
            return await self._refresh_publish_response(tenant, publish_id)

        # Update status to SUCCESS.
        # An UPDATE that owns a clone must not be marked SUCCESS before the
        # relationship transfer succeeds: a failed transfer would otherwise
        # leave a SUCCESS publish whose source is still the live generation.
        # Its SUCCESS is written after complete_update_transfer below.
        publish_repo = self._publish_repo
        update_target_bot_id = (
            (publish_record.extra_config or {}).get("target_bot_id")
            if publish_record.publish_type == PublishType.UPDATE.value
            else None
        )
        if update_target_bot_id:
            # Transfers onto a released clone orphan every relationship.
            # Reclaim first (idempotent) and refuse to complete when the slot
            # now belongs to a competing generation.
            if not self._reclaim_pending_clone(
                tenant=tenant,
                publish_id=publish_id,
                operator=operator,
            ):
                raise PublishConflictError(
                    f"Cannot complete UPDATE publish {publish_id}: target clone "
                    f"{update_target_bot_id} is not reclaimable"
                )
        else:
            publish_repo.update_status(
                publish_id=publish_id,
                tenant=tenant,
                env=env,
                status=PublishStatus.SUCCESS.value,
                modifier=operator,
            )

        # Get bot_repo once for all branches (only if bot operations needed)
        bot_repo = None
        if bot_record is None:
            bot_repo = self._bot_repo
            bot_record = bot_repo.get_by_id(
                publish_record.bot_id, tenant=tenant, env=env
            )
        if bot_repo is None and bot_record is not None:
            bot_repo = self._bot_repo

        # Per D-04: Handle DESTROY cleanup — single atomic transaction
        if publish_record.publish_type == PublishType.STOP.value:
            try:
                if bot_record and bot_repo is not None:
                    bot_repo.complete_stop(
                        bot_id=publish_record.bot_id,
                        tenant=tenant,
                        env=env,
                        modifier=operator,
                    )
                    logger.info(f"Bot {publish_record.bot_id} set to STOPPED")
            except Exception as e:
                logger.warning(f"Failed to stop bot: {e}")

        elif publish_record.publish_type == PublishType.DESTROY.value:
            try:
                if bot_record and bot_repo is not None:
                    bot_repo.complete_destroy(
                        bot_id=publish_record.bot_id,
                        tenant=tenant,
                        env=env,
                        modifier=operator,
                    )
                    logger.info(
                        f"Bot {publish_record.bot_id} set to RELEASED and soft-deleted"
                    )
            except Exception as e:
                logger.warning(f"Failed to cleanup bot after DESTROY: {e}")
        else:
            from secbaas.community.api.bot_manage import BotStatus

            # Handle RESTART publish: if bot was STOPPED, set DB status to ACTIVE so
            # _calculate_bot_status recalculates from device state (newly provisioned devices)
            if publish_record.publish_type == PublishType.RESTART.value:
                if bot_record and bot_repo is not None:
                    try:
                        bot_repo.update_status(
                            bot_id=publish_record.bot_id,
                            tenant=tenant,
                            env=env,
                            status=BotStatus.ACTIVE.value,
                            modifier=operator,
                        )
                        logger.info(
                            f"Bot {publish_record.bot_id} status set to ACTIVE after restart"
                        )
                    except Exception as e:
                        logger.warning(
                            f"Failed to update bot status after RESTART: {e}"
                        )

            # Handle UPDATE publish: transfer relationships from old bot to new
            if publish_record.publish_type == PublishType.UPDATE.value:
                target_bot_id = (publish_record.extra_config or {}).get("target_bot_id")

                # Reclaim before transferring. complete_publish already reclaimed
                # above; this is the second guard for callers that reach the
                # transfer without going through it (admin force-success, a
                # replay after a crash between the two writes).
                if target_bot_id and not self._reclaim_pending_clone(
                    tenant=tenant,
                    publish_id=publish_id,
                    operator=operator,
                ):
                    raise PublishConflictError(
                        f"Cannot transfer UPDATE publish {publish_id}: target "
                        f"clone {target_bot_id} is not reclaimable"
                    )

                if target_bot_id and bot_record and bot_repo is not None:
                    try:
                        rel_repo = self._rel_repo
                        old_rels = rel_repo.list_by_bot_id(
                            bot_id=publish_record.bot_id,
                            tenant=tenant,
                            env=env,
                        )
                        device_uuids = [rel.device_uuid for rel in old_rels]
                        domain = old_rels[0].domain if old_rels else bot_record.domain

                        if not device_uuids:
                            # An UPDATE whose source lost every relationship
                            # still has to finish: the new generation owns the
                            # devices the publish rebuilt, and the source has
                            # nothing left to hand over. Destroying the source
                            # and marking the target FAILED used to leave the
                            # publish stuck on ACTIVE with a live target nobody
                            # could reach.
                            logger.warning(
                                f"UPDATE publish {publish_id}: source bot "
                                f"{publish_record.bot_id} has no device "
                                f"relationships; retiring it without a transfer"
                            )
                            self._transfer_and_complete(
                                publish_id=publish_id,
                                tenant=tenant,
                                env=env,
                                operator=operator,
                                old_bot_id=publish_record.bot_id,
                                new_bot_id=target_bot_id,
                                device_uuids=[],
                                domain=bot_record.domain,
                            )
                            # A DESTROY queued behind this publish can proceed now.
                            await self._dispatch_publishes_waiting_on(
                                tenant, env, publish_id, operator
                            )
                            return await self._refresh_publish_response(
                                tenant, publish_id
                            )

                        self._transfer_and_complete(
                            publish_id=publish_id,
                            tenant=tenant,
                            env=env,
                            operator=operator,
                            old_bot_id=publish_record.bot_id,
                            new_bot_id=target_bot_id,
                            device_uuids=device_uuids,
                            domain=domain,
                        )
                        logger.info(
                            f"UPDATE publish {publish_id}: transferred "
                            f"{len(device_uuids)} devices from old bot "
                            f"{publish_record.bot_id} to new bot {target_bot_id}"
                        )
                        # A DESTROY queued behind this publish can proceed now.
                        await self._dispatch_publishes_waiting_on(
                            tenant, env, publish_id, operator
                        )
                    except Exception:
                        logger.exception(
                            f"Failed to transfer relationships for UPDATE publish "
                            f"{publish_id}"
                        )
                        raise
                elif not target_bot_id:
                    logger.warning(
                        f"No target_bot_id for UPDATE publish {publish_id}, "
                        f"setting old bot ACTIVE"
                    )
                    if bot_record and bot_repo is not None:
                        bot_repo.update_status(
                            bot_id=publish_record.bot_id,
                            tenant=tenant,
                            env=env,
                            status=BotStatus.ACTIVE,
                            modifier=operator,
                        )
            else:
                if (
                    publish_record.publish_type != PublishType.UPDATE_DEVICE.value
                    and bot_record
                    and bot_repo is not None
                ):
                    self._restore_bot_active(
                        publish_record, bot_record, bot_repo, tenant, env, operator
                    )

                if publish_record.publish_type in (
                    PublishType.SCALE_UP.value,
                    PublishType.SCALE_DOWN.value,
                ):
                    target_count = publish_record.replica_desired
                    if target_count is not None:
                        try:
                            bot_repo.update_bot(
                                bot_id=publish_record.bot_id,
                                tenant=tenant,
                                env=env,
                                replica_desired=target_count,
                                modifier=operator,
                            )
                            logger.info(
                                f"Bot {publish_record.bot_id} replica_desired "
                                f"updated to {target_count}"
                            )
                        except Exception:
                            logger.exception(
                                f"Failed to update replica_desired "
                                f"for bot {publish_record.bot_id}"
                            )

        await self._fire_on_publish_terminal(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            status=PublishStatus.SUCCESS.value,
            operator=operator,
            publish_record=publish_record,
        )
        # A DESTROY queued behind this publish can proceed now.
        await self._dispatch_publishes_waiting_on(tenant, env, publish_id, operator)

        return PublishResponse(
            id=publish_record.id,
            bot_id=publish_record.bot_id,
            publish_type=publish_record.publish_type,
            status=PublishStatus.SUCCESS.value,
            stage=PublishStage.SUCCESS.value,
            extra_config=_extra_config_to_publish_config(publish_record.extra_config),
            creator=publish_record.creator,
            modifier=operator,
            gmt_create=publish_record.gmt_create,
            gmt_modified=datetime.now(),
        )

    # ====================================================================
    # TIMEOUT DETECTION
    # ====================================================================
    async def _check_and_handle_timeout(
        self,
        publish_record: PublishRecord,
        tenant: str,
    ) -> None:
        """Check for stale PROCESSING records and fire synthetic FAILED callbacks.

        Records stuck in PROCESSING beyond the configured callback_timeout_seconds
        are treated as timed out. For each, a synthetic DeviceCallbackRequest
        is constructed and passed through handle_device_callback to reuse the
        full callback pipeline (device update, record update, batch/stage check).
        """
        env = get_current_env()
        timeout_seconds = DEFAULT_CALLBACK_TIMEOUT_SECONDS  # default

        publish_config = _extra_config_to_publish_config(publish_record.extra_config)
        if publish_config is not None:
            timeout_seconds = publish_config.callback_timeout_seconds

        record_repo = self._publish_record_repo
        stale_records = record_repo.list_stale_processing_records(
            publish_id=publish_record.id,
            timeout_seconds=timeout_seconds,
            tenant=tenant,
            env=env,
        )

        if not stale_records:
            return

        logger.warning(
            f"[timeout] Found {len(stale_records)} stale PROCESSING records "
            f"for publish_id={publish_record.id}, timeout={timeout_seconds}s"
        )

        for record in stale_records:
            if not record.device_uuid:
                logger.warning(f"[timeout] Skipping record {record.id}: no device_uuid")
                continue

            callback = DeviceCallbackRequest(
                device_uuid=record.device_uuid,
                publish_id=publish_record.id,
                event_type="start",
                result_status="FAILED",
                exit_code=-1,
                stderr=f"Callback timeout after {timeout_seconds}s",
                tenant=tenant,
            )

            try:
                result = await self.handle_device_callback(callback)
                logger.info(
                    f"[timeout] Synthetic FAILED callback processed for "
                    f"record={record.id}, device_uuid={record.device_uuid}, "
                    f"result={result.get('status')}"
                )
            except Exception:
                logger.exception(
                    f"[timeout] Failed to process synthetic callback for "
                    f"record={record.id}"
                )

    # ====================================================================
    # PROGRESS TRACKING
    # ====================================================================
    async def get_publish_progress(
        self,
        tenant: str,
        publish_id: int,
        include_devices: bool = False,
    ) -> PublishProgressResponse | None:
        """
        Get detailed progress statistics for a publish operation.

        Aggregates data from baas_publish, baas_publish_batch, and baas_publish_record
        to provide comprehensive progress tracking.

        Args:
            tenant: Tenant name for isolation
            publish_id: Publish ID to query
            include_devices: If True, include device-level details for retry scenarios

        Returns:
            PublishProgressResponse with detailed progress, or None if not found
        """
        env = get_current_env()
        logger.info(
            f"[get_publish_progress] tenant={tenant}, env={env}, publish_id={publish_id}, "
            f"include_devices={include_devices}"
        )

        # Get publish record
        publish_repo = self._publish_repo
        publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        if publish_record is None:
            logger.warning(f"Publish not found: {publish_id}")
            return None

        # Verify tenant via bot ownership
        bot_repo = self._bot_repo
        bot_record = bot_repo.get_by_id_including_deleted(
            publish_record.bot_id, tenant=tenant, env=env
        )
        if bot_record is None:
            logger.warning(
                f"Tenant mismatch for publish: tenant={tenant}, publish={publish_id}"
            )
            return None

        # Check for timed-out PROCESSING records and fire synthetic callbacks
        await self._check_and_handle_timeout(publish_record, tenant)

        # Re-read publish record after timeout handling (status may have changed)
        publish_record = publish_repo.get_by_id(publish_id, tenant=tenant, env=env)
        logger.info(
            f"[get_publish_progress_after_timeout] publish_id={publish_id} "
            f"status={publish_record.status if publish_record else 'GONE'}"
        )
        if publish_record is None:
            logger.warning(
                f"[get_publish_progress] publish_id={publish_id} "
                f"disappeared after timeout handling"
            )
            return None

        # Get all batches for this publish
        batch_repo = self._publish_batch_repo
        batches = batch_repo.list_by_publish_id(publish_id, tenant, env)

        # Get record counts
        record_repo = self._publish_record_repo
        status_counts = record_repo.count_records_by_publish_id(publish_id, tenant, env)

        logger.info(
            f"[get_publish_progress] publish_id={publish_id} "
            f"status={publish_record.status} "
            f"status_counts={status_counts} "
            f"stage={self._get_current_stage(tenant, publish_id)}"
        )

        # Aggregate stage-level progress
        stages = self._aggregate_stage_progress(
            batches, publish_id, tenant, record_repo
        )

        # Compute overall progress
        overall = self._compute_overall_progress(batches, status_counts)

        # Build timeline
        timeline = ProgressTimeline(
            gmt_create=publish_record.gmt_create,
            gmt_modified=publish_record.gmt_modified,
            estimated_remaining_seconds=None,  # Could be computed based on average batch time
        )

        # Get current stage
        current_stage = self._get_current_stage(tenant, publish_id)

        # Build device details if requested
        device_details: list[BatchDeviceProgress] = []
        failed_devices: list[DeviceOperationResult] = []
        skipped_devices: list[DeviceOperationResult] = []

        if include_devices:
            device_details, failed_devices, skipped_devices = self._get_device_details(
                batches, tenant, record_repo
            )

        # Devices that actually provisioned successfully. SKIPPED records are
        # deliberately excluded: their device never came up, so a publish that
        # swallowed a failure must not look like it reached full capacity.
        succeeded = status_counts.get(PublishRecordResult.SUCCESS.value, 0)
        expected = sum(status_counts.values())
        replica_shortfall = max(0, expected - succeeded)

        return PublishProgressResponse(
            publish_id=publish_record.id,
            status=publish_record.status,
            current_stage=current_stage,
            overall_progress=overall,
            stages=stages,
            timeline=timeline,
            device_details=device_details,
            failed_devices=failed_devices,
            skipped_devices=skipped_devices,
            replica_shortfall=replica_shortfall,
        )

    def _aggregate_stage_progress(
        self,
        batches: list[PublishBatchRecord],
        publish_id: int,
        tenant: str,
        record_repo: Any,
    ) -> list[StageProgress]:
        """Group batches by stage and compute per-stage statistics."""
        env = get_current_env()

        # Group batches by stage
        stage_batches: dict[str, list[PublishBatchRecord]] = {}
        for batch in batches:
            stage = batch.stage
            if stage not in stage_batches:
                stage_batches[stage] = []
            stage_batches[stage].append(batch)

        stages = []
        for stage_name, stage_batch_list in stage_batches.items():
            batches_total = len(stage_batch_list)
            batches_completed = sum(
                1 for b in stage_batch_list if b.status == BatchStatus.COMPLETED.value
            )

            # Determine stage status
            if batches_completed == batches_total:
                stage_status = PublishStatus.SUCCESS.value
            elif batches_completed > 0:
                stage_status = PublishStatus.ACTIVE.value
            else:
                stage_status = PublishStatus.PENDING.value

            # Get device counts for this stage
            stage_device_total = 0
            stage_device_processed = 0
            stage_device_failed = 0

            for batch in stage_batch_list:
                stage_device_total += batch.batch_capacity
                batch_counts = record_repo.count_records_by_batch_id(
                    batch.id, tenant, env
                )
                processed_without_pending = sum(
                    batch_counts.values()
                ) - batch_counts.get("PENDING", 0)
                stage_device_processed += processed_without_pending
                stage_device_failed += batch_counts.get("FAILED", 0)

            stages.append(
                StageProgress(
                    stage=stage_name,
                    status=stage_status,
                    batches_completed=batches_completed,
                    batches_total=batches_total,
                    devices_processed=stage_device_processed,
                    devices_failed=stage_device_failed,
                    devices_total=stage_device_total,
                )
            )

        return stages

    def _compute_overall_progress(
        self, batches: list[PublishBatchRecord], status_counts: dict[str, int]
    ) -> ProgressSummary:
        """Compute overall progress statistics across all batches."""
        total_batches = len(batches)
        completed_batches = sum(
            1 for b in batches if b.status == BatchStatus.COMPLETED.value
        )

        total_devices = sum(b.batch_capacity for b in batches)
        processed_devices = sum(status_counts.values()) - status_counts.get(
            "PENDING", 0
        )
        failed_devices = status_counts.get("FAILED", 0)

        # Compute progress percentage
        if total_devices > 0:
            progress_percentage = (processed_devices / total_devices) * 100.0
        else:
            progress_percentage = 0.0

        return ProgressSummary(
            total_batches=total_batches,
            completed_batches=completed_batches,
            total_devices=total_devices,
            processed_devices=processed_devices,
            failed_devices=failed_devices,
            progress_percentage=min(100.0, progress_percentage),
        )

    def _get_device_details(
        self,
        batches: list[PublishBatchRecord],
        tenant: str,
        record_repo: Any,
    ) -> tuple[
        list[BatchDeviceProgress],
        list[DeviceOperationResult],
        list[DeviceOperationResult],
    ]:
        """Fetch device-level operation details for all batches.

        Returns:
            Tuple of (batch_device_progress_list, failed_devices_list,
            skipped_devices_list)
        """

        env = get_current_env()

        device_repo = self._device_repo
        device_details: list[BatchDeviceProgress] = []
        failed_devices: list[DeviceOperationResult] = []
        skipped_devices: list[DeviceOperationResult] = []

        # Collect all device_ids across batches for a single batch query
        all_device_ids: set[int] = set()
        batch_records_map: dict[int, list[PublishRecordRecord]] = {}
        for batch in batches:
            batch_records = record_repo.list_by_batch_id(batch.id, tenant, env)
            batch_records_map[batch.id] = batch_records
            for rec in batch_records:
                if rec.device_id:
                    all_device_ids.add(rec.device_id)

        # Single query to resolve all device_uuids
        device_map = (
            device_repo.get_by_ids(list(all_device_ids), tenant, env)
            if all_device_ids
            else {}
        )

        for batch in batches:
            batch_records = batch_records_map[batch.id]

            batch_devices: list[DeviceOperationResult] = []
            for rec in batch_records:
                device_rec = device_map.get(rec.device_id) if rec.device_id else None
                device_uuid = device_rec.device_uuid if device_rec else None

                device_result = DeviceOperationResult(
                    device_id=rec.device_id,
                    device_uuid=device_uuid,
                    event_type=rec.event_type,
                    result_status=rec.result_status,
                    result_message=rec.result_message,
                    old_device_id=None,  # Would need to parse from extra_config
                    new_device_id=None,  # Would need to parse from extra_config
                    publish_max_retry_times=_retry_field(
                        rec, "publish_max_retry_times"
                    ),
                    publish_retry_count=_retry_field(rec, "publish_retry_count"),
                    publish_manual_retry_count=_retry_field(
                        rec, "publish_manual_retry_count"
                    ),
                    gmt_create=rec.gmt_create,
                )
                batch_devices.append(device_result)

                # Track failed devices for easy retry access
                if rec.result_status == PublishRecordResult.FAILED.value:
                    failed_devices.append(device_result)
                elif rec.result_status == PublishRecordResult.SKIPPED.value:
                    skipped_devices.append(device_result)

            device_details.append(
                BatchDeviceProgress(
                    batch_id=batch.id,
                    batch_index=batch.batch_index,
                    stage=batch.stage,
                    status=batch.status,
                    devices=batch_devices,
                )
            )

        return device_details, failed_devices, skipped_devices
