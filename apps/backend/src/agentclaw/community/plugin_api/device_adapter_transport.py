"""DeviceAdapterTransport -- HTTP transport to a bot's engine adapter.

Abstracts the single system boundary that ``CronRelayService`` (and any
future relay) crosses: issuing an HTTP request against a bot's engine
adapter, given the ``conn_info`` resolved from
``DeviceService.get_device_connection_v2``.

This is the *only* part of the relay that cannot run in tests — the
real adapter process isn't reachable. Everything above it (device
resolution, permission checks, response shaping) is production code and
runs for real. Implementations:

- ``plugins.prod.device_adapter_transport.HttpDeviceAdapterTransport``
  — builds the adapter URL from ``conn_info`` and forwards over httpx.
- ``plugins.community.device_adapter_transport.CommunityDeviceAdapterTransport``
  — resolves BaaS ``/http-info`` and forwards without any platform-specific SDK.
- ``plugins.local.device_adapter_transport.InMemoryDeviceAdapterTransport``
  — a stateful in-memory cron adapter used by injection tests and local
  boots, so the real relay exercises end-to-end without a live adapter.
"""
from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Optional, Protocol, runtime_checkable

from agentclaw.community.plugin_api.base import Plugin


class DeviceAdapterTimeoutError(TimeoutError):
    """The adapter transport exceeded its request deadline or received HTTP 504."""


class DeviceAdapterNotReadyError(ValueError):
    """The target bot device is offline or not ready to accept HTTP requests."""


class DeviceAdapterEndpointNotFoundError(ValueError):
    """The adapter returned HTTP 404, retaining whether it is the standard route miss."""

    def __init__(self, response_text: str, *, standard_route_missing: bool = False) -> None:
        self.status_code = 404
        self.response_text = response_text
        self.standard_route_missing = standard_route_missing
        super().__init__(f"Adapter returned HTTP 404: {response_text}")


class DeviceAdapterHTTPStatusError(ValueError):
    """The adapter returned a non-success HTTP status other than 404 or 504."""

    def __init__(self, status_code: int, response_text: str) -> None:
        self.status_code = status_code
        self.response_text = response_text
        super().__init__(
            f"Adapter returned HTTP {status_code}: {response_text}"
        )


class DeviceAdapterNotReadyError(ValueError):
    """The provider positively identified the device as not servable now.

    Raised when the transport's connection resolution receives a trusted,
    structured "no active devices / device offline" verdict from the provider
    (e.g. BaaS answers 404/503 ``NO_ACTIVE_DEVICES`` while the bot's device is
    still coming up). That is a self-healing business state, not an upstream
    fault: the caller's answer is the retryable "device not ready" one, not a
    5xx. Still a ``ValueError`` subclass so the transports' documented
    broad-catch contract keeps holding for callers that have not adopted the
    typed error.
    """


@dataclass(frozen=True)
class DeviceAdapterStreamResponse:
    """A lazily consumed adapter response with deterministic cleanup."""

    status_code: int
    headers: Mapping[str, str]
    body: AsyncIterator[bytes]
    close: Callable[[], Awaitable[None]]


@runtime_checkable
class DeviceAdapterTransport(Plugin, Protocol):
    """Forward an HTTP request to a bot's engine adapter."""

    async def invoke(
        self,
        conn_info: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Issue ``method path`` against the adapter described by ``conn_info``.

        Args:
            conn_info: Connection info from
                ``DeviceService.get_device_connection_v2`` — carries the
                base ``url``/``target``, ``headers``, and device type.
            method: HTTP method (GET/POST/PUT/DELETE).
            path: Adapter path, e.g. ``/api/cron`` or ``/api/cron/{id}/run``.
            body: JSON request body, if any.
            params: Query parameters, if any.
            timeout: End-to-end request timeout in seconds. ``None`` uses the
                transport default.

        Returns:
            The adapter's parsed JSON response (an envelope dict, usually
            ``{"success": bool, "data": ...}``).

        Raises:
            DeviceAdapterNotReadyError: The target bot device has no active
                instance or is not ready to accept requests.
            DeviceAdapterEndpointNotFoundError: The runtime has no such endpoint.
            DeviceAdapterHTTPStatusError: The runtime returned another HTTP error
                (other than 404 or 504).
            DeviceAdapterNotReadyError: The provider positively identified the
                device as not servable now (a trusted "no active devices"
                verdict — a retryable business state, not an upstream fault;
                still a ``ValueError``, so callers that have not adopted the
                typed error keep the documented broad-catch behaviour).
            DeviceAdapterTimeoutError: When the request times out (via an explicit
                ``timeout``, the transport's default timeout, or HTTP 504 Gateway
                Timeout from the adapter).
            DeviceOfflineError: The device the request resolves to is no longer
                online/available — e.g. a deterministic "runtime/sandbox no longer
                exists" adapter 500 that the owning transport boundary translates
                into this provider-neutral state (see
                ``core/devices/services/README.md``), so callers degrade it to a
                retryable ``device_unavailable`` reason rather than a link 5xx.
            ValueError: On transport/HTTP failure (prod impl), so callers
                can surface a uniform error envelope.
        """
        ...

    async def stream(
        self,
        conn_info: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: float | None = None,
    ) -> DeviceAdapterStreamResponse:
        """Issue a request without eagerly reading the adapter response body.

        The caller owns ``response.close`` and must call it after the body is
        exhausted or abandoned. Implementations must not expose request-only
        credentials in the response headers.

        Unlike ``invoke``, ``stream`` returns the raw adapter response without
        eagerly reading the body, so transport implementations do not raise
        ``DeviceAdapterHTTPStatusError`` / ``DeviceOfflineError`` here — a
        non-2xx status (including a "sandbox no longer exists" 500) is surfaced
        as the streamed ``DeviceAdapterStreamResponse.status_code`` for the
        caller to interpret. Callers that need the offline-translation contract
        must read a 5xx envelope via ``invoke`` instead.

        Raises:
            DeviceAdapterNotReadyError: The target bot device has no active
                instance or is not ready to accept requests.
            DeviceAdapterTimeoutError: When opening the adapter stream times out.
            ValueError: On transport or connection-resolution failure.
        """
        ...

    async def invoke_multipart(
        self,
        conn_info: dict[str, Any],
        path: str,
        *,
        files: Mapping[str, tuple[str, bytes, str]],
        data: Mapping[str, str],
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """POST one replayable multipart request to the adapter.

        Raises:
            DeviceAdapterNotReadyError: The target bot device has no active
                instance or is not ready to accept requests.
            DeviceAdapterEndpointNotFoundError: The runtime has no such endpoint.
            DeviceAdapterHTTPStatusError: The runtime returned another HTTP error
                (other than 404 or 504).
            DeviceAdapterTimeoutError: When the request times out or receives
                HTTP 504 Gateway Timeout from the adapter.
            ValueError: On transport or connection-resolution failure.
        """
        ...
