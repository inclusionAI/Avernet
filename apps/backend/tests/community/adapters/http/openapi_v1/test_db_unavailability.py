"""Database unavailability answers 503, once per event — not 500 per route.

A pool-exhausted ZDAS/MySQL connection surfaces on every DB-backed route as
``sqlalchemy.exc.ProgrammingError`` carrying the driver's errno 50009
(``get connection ... pool failed, maxConn:10``). Each route reported its own
500 ``[Unhandled exception]``, none retryable, and the incident stream filed
them one by one — a captured production ``GET /openapi/v1/bots`` request is
one of three such routes already.

These tests pin the app-level catch-all's classification:

- a pool exhaustion answers 503 with the fixed envelope message and a
  ``Retry-After`` hint, logged with its traceback under an identifiable
  ``[Public 503]`` prefix;
- the classification keys on the *driver's* errno and message — never on
  ``str(exc)``, SQLAlchemy's wrapper text embeds the statement and bind
  params, which are caller data;
- a genuine SQL defect on the same classification point stays a 500, on both
  surfaces — the whole point of the fixed message rule is that the two cases
  a caller must treat differently (come back later vs. you have a bug) get
  different statuses;
- the internal ``/api`` surface keeps its ``{"detail": ...}`` shape and only
  the status changes.

The production handler is imported and driven through ``TestClient``
(``raise_server_exceptions=False``), the same convention as
``test_upstream_http_status_mapping.py``, so this fails if the wiring in
``app.py`` is deleted rather than green against a local copy of it.
"""

from __future__ import annotations

import pytest
import sqlalchemy.exc
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.openapi_v1.errors_db_unavailability import (
    db_unavailability_status,
)

_REAL_SAMPLE = (
    "50009 (42601): get connection by primary connection pool failed: "
    "maxConn:10, err:resource pool timed out"
)


def _programming_error(message: str, *, errno: int | None = None) -> Exception:
    """A realistic escapee: the DBAPI layer wrapping the driver's answer.

    ``statement``/``params`` stay in the wrapper — classification must not
    read them, and neither does this builder.
    """
    orig = Exception(message)
    if errno is not None:
        orig.errno = errno
    return sqlalchemy.exc.ProgrammingError("SELECT 1", {}, orig)


def _build_app(routes: dict[str, Exception]):
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    for path, failure in routes.items():

        def _register(path: str, failure: Exception) -> None:
            @app.get(path)
            async def _raise(request: Request):
                raise failure

        _register(path, failure)

    return app


def _client(routes: dict[str, Exception]) -> TestClient:
    return TestClient(_build_app(routes), raise_server_exceptions=False)


def _pool_exhausted() -> Exception:
    return _programming_error(_REAL_SAMPLE, errno=50009)


# ── the classification itself ───────────────────────────────────────────────


def test_pool_exhaustion_by_structured_errno_answers_503():
    """The structured key ``orig.errno == 50009`` classifies, markers or no."""
    exc = _programming_error("get connection failed", errno=50009)
    assert db_unavailability_status(exc) == 503


def test_pool_exhaustion_by_driver_signature_falls_back_to_503():
    """No ``errno`` attribute set: the driver's own message still identifies."""
    exc = _programming_error(_REAL_SAMPLE)
    assert db_unavailability_status(exc) == 503


def test_sqlstate_alone_is_not_the_condition():
    """42601 under a PostgreSQL dialect means syntax error, not a dead pool.

    The observed ZDAS error carries 42601, so the number alone cannot be the
    key — a driver answer with that SQLSTATE, no pool marker and no 50009
    must stay on the 500 path.
    """
    orig = Exception("syntax error in the statement")
    orig.errno = None
    orig.sqlstate = "42601"
    sqlstate_only = sqlalchemy.exc.ProgrammingError("SELECT 1", {}, orig)
    assert db_unavailability_status(sqlstate_only) is None


def test_genuine_sql_defect_is_not_unavailability():
    """errno 1064 / SQL syntax stays unclassified."""
    exc = _programming_error(
        "1064 (42000): You have an error in your SQL syntax", errno=1064,
    )
    assert db_unavailability_status(exc) is None


def test_non_dbapi_error_is_not_unavailability():
    """A ``RuntimeError`` mentioning a pool is still the 500 path."""
    assert db_unavailability_status(RuntimeError(_REAL_SAMPLE)) is None


def test_missing_driver_exception_is_not_unavailability():
    """No ``orig`` attached: nothing to classify on, stays on the 500 path."""
    bare = sqlalchemy.exc.ProgrammingError("SELECT 1", {}, None)
    assert db_unavailability_status(bare) is None


# ── the public surface ──────────────────────────────────────────────────────


def test_db_pool_exhaustion_maps_public_503(caplog):
    client = _client({"/openapi/v1/bots": _pool_exhausted()})
    with caplog.at_level("ERROR"):
        resp = client.get("/openapi/v1/bots")
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "1"
    assert resp.json() == {
        "code": 503000,
        "message": "Service Unavailable",
        "data": None,
        "request_id": "",
    }
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "[Public 503]" in message and "ProgrammingError" in message
        for message in messages
    ), "the [Public 503] log line is the recurrence signal an operator greps for"


def test_genuine_sql_error_stays_unhandled_on_the_public_surface(caplog):
    client = _client(
        {
            "/openapi/v1/bots": _programming_error(
                "1064 (42000): You have an error in your SQL syntax",
                errno=1064,
            )
        }
    )
    with caplog.at_level("ERROR"):
        resp = client.get("/openapi/v1/bots")
    assert resp.status_code == 500
    assert resp.json() == {
        "code": 500000,
        "message": "Internal Server Error",
        "data": None,
        "request_id": "",
    }
    messages = [record.getMessage() for record in caplog.records]
    assert any("[Unhandled exception]" in message for message in messages)


def test_plain_runtime_error_stays_unhandled():
    client = _client({"/openapi/v1/bots": RuntimeError("boom")})
    assert client.get("/openapi/v1/bots").status_code == 500


# ── the internal surface ────────────────────────────────────────────────────


def test_internal_route_503_plain_body(caplog):
    client = _client({"/api/internal/probe": _pool_exhausted()})
    with caplog.at_level("ERROR"):
        resp = client.get("/api/internal/probe")
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "1"
    assert resp.json() == {"detail": "Service Unavailable"}
    messages = [record.getMessage() for record in caplog.records]
    assert any("[Mapped 503]" in message for message in messages)


def test_internal_genuine_sql_error_keeps_500():
    client = _client(
        {
            "/api/internal/probe": _programming_error(
                "1064 (42000): You have an error in your SQL syntax",
                errno=1064,
            )
        }
    )
    resp = client.get("/api/internal/probe")
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal Server Error"}
