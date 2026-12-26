"""Normalize mng-daemon error envelopes for query-family command routings.

Extracted from ``_local_paas_service`` so the frozen oversized-file baseline
there keeps shrinking while query routes share one canonical classification.
"""

from __future__ import annotations

from typing import Any


def _daemon_error(result: Any, fallback_message: str) -> tuple[str, Any]:
    """Pick (error_code, message) from an mng-daemon error envelope.

    The documented daemon contract (LOCAL_MNG_WEBSOCKET_PROTOCOL §3.4) sends
    ``error`` as a string code, but real daemons (e.g. AgentPass) have been
    observed returning ``{"error": {"message": ...}}`` — a dict without a
    code and with no top-level ``message``. Feeding the dict straight into
    ``DeviceCreationError`` yields an unmapped ``str(dict)`` error code that
    the HTTP layer classifies as a server-side 500 and drops the daemon's
    root-cause message.

    Normalization rules (fail-closed to the fallbacks):
    - ``error`` str → use it as the code (documented contract).
    - ``error`` dict → use its ``code`` field if a str, else classify the
      envelope as ``DAEMON_ERROR`` and never leak the raw dict as a code.
    - message precedence: the top-level ``message`` as-is when truthy
      (callers render it via ``_normalize_message``, which also understands
      the list-of-dicts shape documented for WebSocket error responses),
      else the dict's ``error.message`` when a str, else the fallback text.

    Returns:
        (error_code, message) with error_code always a str; message keeps
        its raw shape for caller-side normalization.
    """
    error = result.get("error")
    message = result.get("message")
    if isinstance(error, str) and error:
        code = error
    elif isinstance(error, dict):
        inner_code = error.get("code")
        code = (
            inner_code if isinstance(inner_code, str) and inner_code else "DAEMON_ERROR"
        )
    else:
        code = "QUERY_FAILED"
    if message:
        resolved: Any = message
    elif isinstance(error, dict):
        resolved = error.get("message")
        resolved = resolved if isinstance(resolved, str) and resolved else ""
    else:
        resolved = ""
    return code, resolved or fallback_message
