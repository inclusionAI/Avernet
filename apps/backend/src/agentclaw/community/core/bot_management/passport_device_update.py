"""Observation contract for current-device Passport header updates."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import httpx

from agentclaw.community.core.devices.errors import DeviceHeaderUpdateFailure
from agentclaw.community.core.devices.models import AllocatedDevice
from agentclaw.community.log import get_logger

logger = get_logger()


@dataclass(frozen=True, slots=True)
class PassportDeviceUpdate:
    """A concrete update result containing only Bot and device locators."""

    bot_id: str
    owner_id: str
    tenant_id: str
    binding_id: int
    device: AllocatedDevice
    role: Literal["personal", "draft"]
    sandbox_id: str
    failure_reason: str | None


def replacement_apply_reason(operation_id: str) -> str:
    """Correlate the allocation actually made by a guarded device restart."""
    return f"Automatic device recovery [recovery:{operation_id}]"


def observe_passport_device_update(
    observer: Callable[[PassportDeviceUpdate], None],
    bot_id: str,
    bot: dict,
    binding_id: int,
    device: AllocatedDevice,
    *,
    updated_devices: list[dict] | None = None,
    direct_update_succeeded: bool = False,
    error: Exception | None = None,
) -> None:
    tenant_id = bot.get("avernet_tenant")
    owner_id = bot.get("owner_id")
    if not tenant_id or not owner_id:
        return
    try:
        failure_reason = None
        if error is not None:
            sandbox_id = None
            failure_reason = "device_update_failed"
            # Provider wrappers preserve typed cause and existing public error text.
            cause: BaseException | None = error
            for _ in range(8):
                if cause is None:
                    break
                if isinstance(cause, DeviceHeaderUpdateFailure):
                    sandbox_id = cause.sandbox_id
                if isinstance(cause, httpx.HTTPStatusError):
                    failure_reason = f"http_{cause.response.status_code}"
                cause = cause.__cause__
            targets = [sandbox_id]
        elif direct_update_succeeded:
            targets = [device.device_props.get("sandbox_id")]
        else:
            targets = [entry.get("paas_device_id") for entry in updated_devices or []]
        locator = AllocatedDevice(
            device_id=device.device_id,
            device_provider=device.device_provider,
            device_props={
                key: device.device_props[key]
                for key in ("sandbox_id", "bot_uuid", "device_uuid")
                if isinstance(device.device_props.get(key), str)
            },
        )
        for target in targets:
            if isinstance(target, str) and target:
                observer(PassportDeviceUpdate(
                    bot_id=bot_id,
                    owner_id=owner_id,
                    tenant_id=tenant_id,
                    binding_id=binding_id,
                    device=locator,
                    role="draft" if bot.get("bot_type") == "service" else "personal",
                    sandbox_id=target,
                    failure_reason=failure_reason,
                ))
    except Exception:
        # An observer or queue failure must not change the Passport callback.
        logger.warning(
            "[passport_device_update] observer_failed bot_id=%s binding_id=%s",
            bot_id, binding_id,
        )
