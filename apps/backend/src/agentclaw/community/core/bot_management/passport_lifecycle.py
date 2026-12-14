"""Lifecycle admission for Passport device refresh targets."""

from agentclaw.community.core.devices.models import DeviceBindingStatus
from agentclaw.community.log import get_logger

logger = get_logger(__name__)


PASSPORT_RUNTIME_STATUSES = frozenset({
    DeviceBindingStatus.ACTIVE,
    DeviceBindingStatus.PENDING,
})


def skipped_passport_target(
    *, bot_id: str, user_id: str, binding_id: int | None,
    bot_status: str, binding_status: str, reason: str,
) -> dict:
    """Report a lifecycle skip without producing a device-update observation."""
    logger.info(
        "[passport_hot_update] Skipping target: bot_id=%s, user_id=%s, "
        "bot_status=%s, binding_id=%s, binding_status=%s, reason=%s",
        bot_id, user_id, bot_status, binding_id, binding_status, reason,
    )
    return {"skipped": True, "reason": reason, "bindings": []}
