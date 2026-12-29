"""Classify only positively identified device-read unavailability."""

import httpx

from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
    BaasTransientServiceError,
)


def raise_if_unavailable(error: Exception) -> None:
    if isinstance(error, BaasNoActiveDevicesError):
        raise DeviceOfflineError("Device is offline") from error
    if isinstance(error, httpx.HTTPStatusError) and error.response.status_code >= 500:
        # The upstream spoke: a server error means the device-side call cannot
        # be served right now. That is positively identified temporary
        # unavailability — the class the services README assigns to "timeout、
        # 5xx 等无法确认设备状态的暂时连接故障" — never a caller verdict, so
        # statuses below 500 stay raw and loud. Only BaasNoActiveDevicesError
        # carries a provider-confirmed offline verdict; a proxy/BaaS 503 "no
        # active devices" is a startup-window transient per the README, so the
        # status alone must never promote this to DeviceOfflineError.
        raise DeviceConnectionUnavailableError("Device connection unavailable") from error
    if isinstance(error, (BaasTransientServiceError, httpx.RequestError)):
        raise DeviceConnectionUnavailableError("Device connection unavailable") from error
