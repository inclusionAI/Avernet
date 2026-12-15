"""Validate manual retries and claim failed UPDATEs before provider I/O."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from secbaas.community.api.device_manage import DeviceOperationOutcome, DeviceStatus
from secbaas.community.api.publish_manage import (
    PublishRecordResult,
    PublishStatus,
    PublishType,
)
from secbaas.community.core.utils.provision_retry import (
    attempt_started_at,
    retry_backoff_seconds,
)
from secbaas.community.logger import get_logger

from ._publish_retry_orchestrator import STAGE_CLEANUP_MESSAGE, _retry_field

if TYPE_CHECKING:
    from secbaas.community.core.repository.publish import PublishRecord
    from secbaas.community.core.repository.publish_record import PublishRecordRecord

    from ._publish_service import DefaultPublishService

logger = get_logger("core-service")


def is_failed_update(publish: PublishRecord) -> bool:
    return bool(
        publish.publish_type == PublishType.UPDATE.value
        and publish.status == PublishStatus.FAILED.value
    )


async def _retry_claimed_update(
    service: DefaultPublishService,
    env: str,
    record: PublishRecordRecord,
    tenant: str,
    operator: str,
    previous: int,
) -> None:
    """An accepted manual UPDATE gets one dispatch, even with budget left."""
    if previous:
        await asyncio.sleep(retry_backoff_seconds(previous))
    reason = "Device could not be reset for retry"
    outcome = None
    try:
        if await service._reset_device_for_retry(record, tenant, operator):
            outcome = await service._provision_record_attempt(
                record=record,
                tenant=tenant,
                operator=operator,
                publish_id=record.publish_id,
            )
            if outcome is DeviceOperationOutcome.HOOK_PENDING:
                return
            reason = f"Manual UPDATE failed: {outcome}"
    except Exception:
        logger.exception(f"[retry] UPDATE dispatch raised record={record.id}")
        reason = "Manual UPDATE dispatch failed"

    if outcome is DeviceOperationOutcome.COMPLETED:
        await service._finalize_record_success(record, tenant, operator)
        return

    # No callback will settle a synchronous failure. A racing callback
    # that already settled the attempt must keep its result.
    if service._publish_record_repo.update_result_if_processing(
        record_id=record.id,
        tenant=tenant,
        env=env,
        result_status="FAILED",
        result_message=reason,
        modifier=operator,
    ):
        logger.error(f"[retry] UPDATE failed record={record.id} reason={reason}")
        service._device_repo.update_status_by_device_uuid(
            device_uuid=record.device_uuid,
            tenant=tenant,
            env=env,
            status=DeviceStatus.FAILED.value,
            modifier=operator,
        )
        await service._check_batch_completion(
            tenant=tenant,
            batch_id=record.batch_id,
            publish_id=record.publish_id,
        )


async def claim_update_retries(
    service: DefaultPublishService,
    env: str,
    tenant: str,
    publish: PublishRecord,
    operator: str,
    candidates: list[tuple[PublishRecordRecord, int]],
) -> bool:
    from ._publish_service import _BOT_PUBLISH_LOCK_EXPIRE_SECONDS

    # Claim every eligible record before the first provider call. An inline
    # completion must see its siblings in flight, not as old failures.
    publish_id = publish.id
    bot = service._bot_repo.get_by_id(publish.bot_id, tenant=tenant, env=env)
    if bot is None:
        return False
    # Serialize with create_publish, but release the lock before provider I/O.
    with service._lock_service.try_lock(
        f"bot:publish:{tenant}:{env}:{bot.bot_uuid}",
        expire_seconds=_BOT_PUBLISH_LOCK_EXPIRE_SECONDS,
    ) as lock:
        if not lock.acquired:
            logger.info(f"[retry] publish lock busy publish_id={publish_id}")
            return False
        claimed = service._publish_repo.claim_failed_update(
            tenant=tenant,
            env=env,
            publish_id=publish_id,
            modifier=operator,
            attempt_started_at=attempt_started_at(),
            cleanup_message=STAGE_CLEANUP_MESSAGE,
            expected_counts={row.id: count for row, count in candidates},
        )
    logger.info(
        f"[retry] UPDATE publish_id={publish_id} claimed={claimed} "
        f"records={len(candidates)}"
    )
    if not claimed:
        return False
    for row, count in candidates:
        await _retry_claimed_update(service, env, row, tenant, operator, count)
    return True


async def dispatch_update_retries(
    service: DefaultPublishService,
    env: str,
    tenant: str,
    publish: PublishRecord,
    operator: str,
    candidates: list[tuple[PublishRecordRecord, int]],
    accepted: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
) -> None:
    claimed = await claim_update_retries(
        service, env, tenant, publish, operator, candidates
    )
    for row, count in candidates:
        item = {"record_id": row.id, "device_uuid": row.device_uuid}
        if claimed:
            accepted.append({**item, "publish_manual_retry_count": count + 1})
        else:
            skipped.append(
                {
                    **item,
                    "error_code": "RECORD_NOT_FAILED",
                    "message": "Publish or retry state changed before claim",
                }
            )


def retry_in_flight(records: list[PublishRecordRecord]) -> bool:
    return any(
        row.result_status == PublishRecordResult.PROCESSING.value
        and _retry_field(row, "publish_manual_retry_count") > 0
        for row in records
    )
