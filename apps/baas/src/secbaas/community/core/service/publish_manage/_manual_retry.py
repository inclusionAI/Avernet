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

if TYPE_CHECKING:
    from secbaas.community.core.repository.publish import PublishRecord
    from secbaas.community.core.repository.publish_record import PublishRecordRecord

    from ._publish_service import DefaultPublishService

logger = get_logger("core-service")
BOT_PUBLISH_LOCK_EXPIRE_SECONDS = 300


def validate_retry(
    service: DefaultPublishService,
    *,
    tenant: str,
    env: str,
    publish_id: int,
    device_uuid: str,
    max_manual_retries: int,
) -> tuple[PublishRecordRecord, PublishRecord, int]:
    """Validate every precondition for an operator-authorized device retry.

    Returns the device record, publish and expected manual attempt count.
    Raises ValueError prefixed with a
    stable error code that the HTTP layer maps to a status.
    """
    publish = service._publish_repo.get_by_id(publish_id, tenant, env)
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

    device = service._device_repo.get_by_device_uuid(
        device_uuid=device_uuid, tenant=tenant, env=env, status=None
    )
    if device is None:
        raise ValueError(f"DEVICE_NOT_IN_PUBLISH: device_uuid={device_uuid}")

    record = service._publish_record_repo.get_by_device_id_and_publish_id(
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

    state = service._publish_record_repo.get_retry_state(record.id, tenant, env)
    if state is None or not service._provider_supports_retry(record, tenant, env):
        raise ValueError(
            f"PROVIDER_RETRY_UNSUPPORTED: device_uuid={device_uuid} "
            f"provider is not retryable"
        )
    if state.publish_manual_retry_count >= max_manual_retries:
        raise ValueError(
            f"MANUAL_RETRY_EXHAUSTED: record_id={record.id} already retried "
            f"{state.publish_manual_retry_count} times "
            f"(limit={max_manual_retries})"
        )
    return record, publish, state.publish_manual_retry_count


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
    # Claim every eligible record before the first provider call. An inline
    # completion must see its siblings in flight, not as old failures.
    publish_id = publish.id
    bot = service._bot_repo.get_by_id(publish.bot_id, tenant=tenant, env=env)
    if bot is None:
        return False
    # Serialize with create_publish, but release the lock before provider I/O.
    with service._lock_service.try_lock(
        f"bot:publish:{tenant}:{env}:{bot.bot_uuid}",
        expire_seconds=BOT_PUBLISH_LOCK_EXPIRE_SECONDS,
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


async def retry_failed_records(
    service: DefaultPublishService,
    env: str,
    tenant: str,
    publish: PublishRecord,
    operator: str,
    records: list[PublishRecordRecord],
    budget: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep individual refusals, then dispatch eligible UPDATE records together."""
    accepted, skipped, candidates = [], [], []
    resume = (
        publish.publish_type == PublishType.UPDATE.value
        and publish.status == PublishStatus.FAILED.value
    )
    for record in records:
        item = {"record_id": record.id, "device_uuid": record.device_uuid}
        try:
            if not record.device_uuid:
                raise ValueError("DEVICE_NOT_IN_PUBLISH: record carries no device_uuid")
            if resume:
                row, _, count = validate_retry(
                    service,
                    tenant=tenant,
                    env=env,
                    publish_id=publish.id,
                    device_uuid=record.device_uuid,
                    max_manual_retries=budget,
                )
                candidates.append((row, count))
            else:
                result = await service.retry_device(
                    tenant=tenant,
                    publish_id=publish.id,
                    device_uuid=record.device_uuid,
                    operator=operator,
                    max_manual_retries=budget,
                )
                accepted.append(
                    {
                        **item,
                        "publish_manual_retry_count": result[
                            "publish_manual_retry_count"
                        ],
                    }
                )
        except ValueError as exc:
            code, _, detail = str(exc).partition(": ")
            skipped.append({**item, "error_code": code, "message": detail or code})
            if code == "PUBLISH_TERMINAL":
                break
    if candidates:
        await _dispatch_updates(
            service, env, tenant, publish, operator, candidates, accepted, skipped
        )
    return accepted, skipped


async def _dispatch_updates(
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
