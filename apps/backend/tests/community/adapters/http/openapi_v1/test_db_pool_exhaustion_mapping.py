"""A transient DB pool exhaustion answers a retryable 503, not an unmapped 500.

Production shape (Dima 2026121600121773210, agentclaw 2026-12-16): the
ZDAS-proxied mysql driver fails pool acquisition with errno 50009 and a
``pool failed … resource pool timed out`` message; SQLAlchemy wraps it as
``sqlalchemy.exc.ProgrammingError`` and the public surface answers 500.
The fingerprint requires the pool wording so a genuine SQL defect (syntax,
undefined column) never rides this branch — those stay unmapped and keep
answering 500 so they remain visible as defects.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.exc import OperationalError, ProgrammingError

from agentclaw.community.adapters.http.openapi_v1.responses import (
    mapped_error_response,
)


class _DriverError(Exception):
    """Duck-typed driver error: the production shape without the dependency.

    ``mysql.connector`` is not a declared backend dependency, so the
    production error is reproduced with the two fields the fingerprint
    reads: the message and ``errno``.
    """

    def __init__(self, message: str, errno: int | None = None) -> None:
        super().__init__(message)
        self.errno = errno


# Verbatim from the 2026-12-16 agentclaw production log:
# sqlalchemy.exc.ProgrammingError: (mysql.connector.errors.ProgrammingError)
# 50009 (42601): get connection for db:obv10_agentclawdb_gzhost pool failed,
# maxConn:10, err:resource pool timed out
_PRODUCTION_POOL_MESSAGE = (
    "50009 (42601): get connection for db:obv10_agentclawdb_gzhost pool "
    "failed, maxConn:10, err:resource pool timed out"
)


def _request() -> Request:
    return Request({"type": "http", "headers": []})


def test_pool_exhaustion_maps_to_retryable_503_with_fixed_message():
    exc = ProgrammingError(
        "SELECT 1", {}, _DriverError(_PRODUCTION_POOL_MESSAGE, 50009)
    )
    response = mapped_error_response(exc, _request())
    assert response is not None
    assert response.status_code == 503
    assert response.headers["retry-after"] == "3"
    body = response.body.decode()
    assert "Service temporarily unavailable" in body
    # The fixed-message rule: the internal db name and pool size never echo.
    assert "obv10_agentclawdb_gzhost" not in body
    assert "maxConn" not in body


def test_pool_wording_without_errno_maps_when_timeout_text_present():
    exc = OperationalError(
        "SELECT 1",
        {},
        _DriverError(
            "50009 (42601): mysql pool failed, err:resource pool timed out", None
        ),
    )
    response = mapped_error_response(exc, _request())
    assert response is not None
    assert response.status_code == 503


def test_syntax_programming_error_stays_unmapped():
    exc = ProgrammingError(
        "SELECT broken",
        {},
        _DriverError(
            "1064 (42000): You have an error in your SQL syntax", 1064
        ),
    )
    assert mapped_error_response(exc, _request()) is None


def test_lost_connection_operational_error_stays_unmapped():
    exc = OperationalError(
        "SELECT 1",
        {},
        _DriverError(
            "2006 (HY000): Lost connection to MySQL server during query", 2006
        ),
    )
    assert mapped_error_response(exc, _request()) is None


def test_pool_wording_on_a_non_sqlalchemy_error_stays_unmapped():
    assert (
        mapped_error_response(RuntimeError(_PRODUCTION_POOL_MESSAGE), _request())
        is None
    )
