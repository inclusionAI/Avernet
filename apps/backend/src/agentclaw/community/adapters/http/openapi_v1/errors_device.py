"""Envelope mapping rows for device-filesystem errors (openapi_v1).

Merged into ``responses.ENVELOPE_ERRORS`` — the single ``isinstance``-ordered
map stays at the ``responses`` module (one authoritative ordering, first match
wins). Only the table rows live here, mirroring the per-domain
``errors_skill_center`` / ``errors_service_publish`` split, so the shared
``responses.py`` module cap is not consumed by every device-verdict change.
Import-light by design — no HTTP stack, only the device-filesystem error types.
"""

from agentclaw.community.core.devices.services.device_filesystem import (
    DevicePathForbiddenError,
    DevicePathIsNotDirectoryError,
)

DEVICE_ENVELOPE_ERRORS: dict[type[Exception], tuple[int, str]] = {
    DevicePathIsNotDirectoryError: (400, "Path is not a directory"),
    DevicePathForbiddenError: (403, "Path is not accessible"),
}

__all__ = ["DEVICE_ENVELOPE_ERRORS"]
