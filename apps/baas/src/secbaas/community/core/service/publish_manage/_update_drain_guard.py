"""Fail-closed drain guard for in-place device updates.

The BaaS publish UPDATE batch must not replace a device runtime while it still
has active ClawMind sessions. An unreadable session store is treated the same
way: an observation failure must never authorize a destructive update.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from secbaas.community.api.device_manage import DeviceStatus
from secbaas.community.api.publish_manage import DrainResult, PublishRecordResult
from secbaas.community.logger import get_logger

logger = get_logger("core-service")


def unknown_drain_result(start_time: Any) -> DrainResult:
    """Return a fail-closed drain result when session state cannot be read."""
    from datetime import datetime

    return DrainResult(
        success=False,
        sessions_remaining=0,
        duration_seconds=(datetime.now() - start_time).total_seconds(),
        timeout_reached=False,
    )


def mark_device_updating(
    device_repo: Any, tenant: str, env: str, device_record: Any
) -> None:
    """Move a device to UPDATING before its live sessions are drained."""
    logger.info(
        "Setting device %s (uuid=%s) to UPDATING",
        device_record.id,
        device_record.device_uuid,
    )
    device_repo.update_status_by_device_uuid(
        device_uuid=device_record.device_uuid,
        tenant=tenant,
        env=env,
        status=DeviceStatus.UPDATING.value,
    )


async def drain_or_defer_update(
    *,
    drain: Callable[..., Awaitable[Any]],
    tenant: str,
    env: str,
    device_record: Any,
    record: Any,
    device_repo: Any,
    record_repo: Any,
    drain_timeout: int,
    operator: str,
    previous_status: str,
) -> str | None:
    """Drain before an update; return a failure reason when it must be deferred.

    Returns ``None`` when the device is idle and the caller may continue.
    Otherwise restores the device status, marks the record FAILED and returns
    the failure message that was persisted.
    """
    try:
        result = await drain(
            tenant=tenant, device_id=device_record.id, timeout_seconds=drain_timeout
        )
    except Exception:
        logger.exception("Device %s drain check failed", device_record.id)
        reason = "Update deferred: drain state unavailable"
    else:
        if result.success:
            return None
        reason = (
            f"Update deferred: {result.sessions_remaining} active sessions "
            f"remained after {drain_timeout}s drain timeout"
            if result.timeout_reached
            else "Update deferred: drain state unavailable"
        )
    logger.warning("Device %s deferred from update: %s", device_record.id, reason)
    try:
        device_repo.update_status_by_device_uuid(
            device_uuid=device_record.device_uuid,
            tenant=tenant,
            env=env,
            status=previous_status,
        )
    except Exception:
        logger.exception(
            "Device %s may remain UPDATING; needs manual reconciliation",
            device_record.id,
        )
    try:
        record_repo.update_result(
            record_id=record.id,
            tenant=tenant,
            env=env,
            result_status=PublishRecordResult.FAILED.value,
            result_message=reason,
            modifier=operator,
        )
    except Exception:
        logger.exception("Record %s may stay pending", record.id)
    return reason
