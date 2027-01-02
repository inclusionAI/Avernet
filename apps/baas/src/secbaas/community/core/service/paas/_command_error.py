"""Classification of ``status == "error"`` command envelopes.

Routing/UDS envelopes carry a taxonomy error code string in ``error``
(e.g. WORKER_OFFLINE, CONTAINER_NOT_FOUND). The mng daemon's dynamic
business errors instead arrive as ``{"message": ...}`` dicts with no
machine-generated code (e.g. the desktop AgentPass lic daemon not
running). A dict must not leak into ``DeviceCreationError.error_code``:
the HTTP mapping table matches on strings, so the dict would fall to the
unmapped-500 branch and drop the actionable daemon message. Per D-03
(translate platform-specific errors to unified codes at the
implementation layer before raising), dict-shaped errors are classified
as device-side unavailability (DEVICE_UNAVAILABLE) while the daemon's
message is preserved.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from secbaas.community.api.device_manage import DeviceCreationError


def _normalize_message(raw_message: str | list | Any) -> str:
    """Normalize message field to string.

    Handles cases where message is a list of dicts (from WebSocket error responses)
    or a plain string.

    Args:
        raw_message: Raw message from result (str, list, or other)

    Returns:
        Normalized string message
    """
    if isinstance(raw_message, list):
        parts = []
        for item in raw_message:
            if isinstance(item, dict) and "message" in item:
                parts.append(str(item["message"]))
            else:
                parts.append(str(item))
        return "; ".join(parts)
    return str(raw_message)


def _extract_command_error(
    result: Mapping[str, Any],
    *,
    default_code: str,
    default_message: str,
) -> tuple[str, str]:
    """Extract ``(error_code, message)`` from an ``status == "error"`` envelope.

    String taxonomy codes pass through unchanged; dict-shaped mng dynamic
    errors are classified as DEVICE_UNAVAILABLE with the daemon's message
    preserved (envelope ``message`` and ``default_message`` as fallbacks).
    A missing/empty ``error`` keeps the caller-supplied default code.

    Args:
        result: The command result envelope checked as ``status == "error"``.
        default_code: Code used when ``error`` is missing or empty.
        default_message: Message fallback when the envelope carries none.

    Returns:
        ``(error_code, message)`` ready for ``DeviceCreationError``.
    """
    error_field = result.get("error")
    if isinstance(error_field, str) and error_field:
        return (
            error_field,
            _normalize_message(result.get("message", default_message)),
        )
    if isinstance(error_field, dict):
        detail = error_field.get("message")
        if detail is None or detail == "":
            detail = result.get("message", default_message)
        return "DEVICE_UNAVAILABLE", _normalize_message(detail)
    return (
        default_code,
        _normalize_message(result.get("message", default_message)),
    )


def raise_command_error(
    result: Mapping[str, Any],
    *,
    default_code: str,
    default_message: str,
    context: dict[str, Any] | None = None,
) -> None:
    """Classify an ``status == "error"`` envelope and raise ``DeviceCreationError``.

    Args:
        result: The command result envelope checked as ``status == "error"``.
        default_code: Code used when ``error`` is missing or empty.
        default_message: Message fallback when the envelope carries none.
        context: Optional diagnostic context attached to the exception.

    Raises:
        DeviceCreationError: Always; with the classified code and message.
    """
    code, message = _extract_command_error(
        result, default_code=default_code, default_message=default_message
    )
    raise DeviceCreationError(error_code=code, message=message, context=context)
