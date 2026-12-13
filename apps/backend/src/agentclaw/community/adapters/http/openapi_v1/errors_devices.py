"""HTTP envelope mappings for device/BaaS lifecycle errors.

These errors surface through ``BaasService`` directly (not through a
``ConnInfoBuilder``) and arrive raw from BaaS. They share the 502
upstream-dependency status with the builder-translated equivalents
(``DeviceOfflineError``) but with a distinct message so callers can
tell the raw BaaS answer from the builder-translated one.
"""

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
)

DEVICES_ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    # BaaS itself answered NO_ACTIVE_DEVICES (404/503) for this bot: the same
    # upstream lifecycle state DeviceOfflineError captures on the builder leg
    # (``BaasConnInfoBuilder`` translates it there), arriving raw from a
    # surface that resolves through ``BaasService`` directly instead of a
    # ConnInfoBuilder. Still 502 (upstream dependency), distinct message so
    # callers can tell the raw BaaS answer from the builder-translated one.
    BaasNoActiveDevicesError: (502, "Bot has no active device on BaaS"),
}
