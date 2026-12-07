"""Outbound HTTP error-status policy for the BaaS web surface.

BaaS never answers with a ``5xx`` status (ADR-0020). Conditions that are
genuinely server-side — an unreachable PaaS backend, a missing deployment
setting, an unimplemented operation — are reported to the caller as a client-
visible failure with the same ``error_code`` that previously carried the
``5xx``, so clients keep mapping on ``error_code`` rather than on a status
class.

Call :func:`client_error_from_server_condition` wherever a status arrives as a
*value* (a lookup-table default, a proxied upstream status). A literal status
at a raise site should be written as ``status.HTTP_400_BAD_REQUEST`` directly.
"""

from http import HTTPStatus

SERVER_CONDITION_STATUS = HTTPStatus.BAD_REQUEST.value


def client_error_from_server_condition(status_code: int) -> int:
    """Map a would-be ``5xx`` status to the status BaaS actually sends.

    Args:
        status_code: The status the condition would have produced before
            ADR-0020, or any status computed at runtime (e.g. an upstream
            response status).

    Returns:
        ``400`` when ``status_code`` is in the ``5xx`` range, otherwise
        ``status_code`` unchanged. ``4xx`` values pass through so callers can
        reuse this on statuses that were already client errors.
    """
    if status_code >= 500:
        return SERVER_CONDITION_STATUS
    return status_code
