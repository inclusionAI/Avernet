"""Stable BaaS Service error contract shared by implementation and consumers."""

from __future__ import annotations


class BaasServiceError(Exception):
    """Base error for BaaS Service failures."""


class BaasBotNotFoundError(BaasServiceError):
    """BaaS confirms that the target Bot no longer exists."""


class BaasBotDestroyInProgressError(BaasServiceError):
    """BaaS confirms that a destroy is already in progress for the target Bot.

    Raised on the 400 INVALID_REQUEST "Bot is already being destroyed"
    response, which the BaaS side produces when the Bot is already in
    DESTROYING state (a duplicate/concurrent destroy hit its state guard).
    The destroy goal is owned by the in-flight request, so this is a
    suppressed duplicate rather than a fresh failure: the shared client
    already surfaces it at INFO level. Caller-level ERROR handling of this
    typed error is tracked separately (Dima deployment observation item).
    """


class BaasPublishNotFoundError(BaasServiceError):
    """BaaS confirms that the publish workflow does not exist (or is hidden)."""


class BaasNoDevicesFoundError(BaasServiceError):
    """BaaS confirms that the Bot has no device records."""


class BaasNoActiveDevicesError(BaasServiceError):
    """BaaS confirms that the Bot currently has no active device."""

    error_code = "NO_ACTIVE_DEVICES"

    def __init__(self, *, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(
            f"BaaS device is offline: status={status_code} "
            f"error={self.error_code}"
        )


class BaasTransientServiceError(BaasServiceError):
    """BaaS transport or 5xx failure that may succeed on a later attempt."""


__all__ = [
    "BaasBotDestroyInProgressError",
    "BaasBotNotFoundError",
    "BaasNoDevicesFoundError",
    "BaasNoActiveDevicesError",
    "BaasPublishNotFoundError",
    "BaasServiceError",
    "BaasTransientServiceError",
]


class BaasDeviceRetryError(BaasServiceError):
    """A failed-device retry refusal or unavailable BaaS response."""

    def __init__(self, message: str, status_code: int = 502):
        self.status_code = status_code
        super().__init__(message)
