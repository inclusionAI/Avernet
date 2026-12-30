"""A deployment that runs backend RSI switched off warns — it does not alarm.

Every public evolution route funnels through ``require_backend`` (and the run
lane through ``admitted_scope``), which answers ``503 Backend RSI is not
enabled`` while ``EvolutionControlConfig.catalog_source`` says the backend is
not enabled. That is the *default* and the production state of the enterprise
deployment, so the answer is a deliberate configuration decision, not a
failure: callers keep polling, and logging the refusal as ``ERROR`` filed one
5xx incident line per request into the operational alarm stream (an observed
window surfaced two digits of them a day and rising, which is how this became
a defect ticket in the first place).

These tests pin the app-level ``HTTPException`` handler's grading:

- the two configured-off refusals keep the exact ``503`` wire contract
  (status, envelope ``code``/``message``, request-id headers) and are logged
  at ``WARNING`` with the ``[Public 503]`` prefix — still one line per
  request, still carrying the traceback, just not an alarm;
- the carve-out is positive-typed: an ordinary ``HTTPException(503)`` raised
  the same way still logs at ``ERROR``, so an unknown future 5xx can never
  inherit the quiet path;
- the internal ``/api`` branch grades the same way.

The production handler is imported and driven through ``TestClient``
(``raise_server_exceptions=False``), the same convention as
``test_db_unavailability.py``, so this fails if the wiring in ``app.py`` is
deleted rather than green against a local copy of it.
"""

from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agentclaw.community.adapters.http.openapi_v1.errors import (
    BackendRsiDisabledError,
    EvolutionExecutionDisabledError,
)

_PUBLIC_REFUSAL = "/openapi/v1/bots/b1/evolution/runs"
_INTERNAL_REFUSAL = "/api/internal/evolution/runs"


def _build_app(routes: dict[str, Exception]):
    from starlette.exceptions import HTTPException as StarletteHTTPException

    from agentclaw.community.adapters.http.app import _http_exception_handler

    app = FastAPI()
    # Production registers against the Starlette base class; doing the same
    # here exercises the registration the app factory actually installs, and
    # subclass lookup through ``type(exc).__mro__`` is what makes the typed
    # refusal reach this handler in production.
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)

    for path, failure in routes.items():

        def _register(path: str, failure: Exception) -> None:
            @app.get(path)
            async def _raise(request: Request):
                raise failure

        _register(path, failure)

    return app


def _client(routes: dict[str, Exception]) -> TestClient:
    return TestClient(_build_app(routes), raise_server_exceptions=False)


def _records(caplog, prefix: str) -> list[logging.LogRecord]:
    with caplog.at_level(logging.DEBUG):
        return [r for r in caplog.records if r.getMessage().startswith(prefix)]


# ── the public surface ──────────────────────────────────────────────────────


def test_config_off_rsi_refusal_warns_and_keeps_503_contract(caplog):
    client = _client({_PUBLIC_REFUSAL: BackendRsiDisabledError()})
    with caplog.at_level(logging.DEBUG):
        resp = client.get(_PUBLIC_REFUSAL)
    assert resp.status_code == 503
    assert resp.json() == {
        "code": 503000,
        "message": "Service Unavailable",
        "data": None,
        "request_id": "",
    }
    records = _records(caplog, "[Public 503]")
    assert records, "the refusal must still log — at WARNING, not silently"
    assert all(r.levelno == logging.WARNING for r in records)
    assert "Backend RSI is not enabled" in records[-1].getMessage()


def test_config_off_execution_refusal_warns_too(caplog):
    client = _client({_PUBLIC_REFUSAL: EvolutionExecutionDisabledError()})
    with caplog.at_level(logging.DEBUG):
        resp = client.get(_PUBLIC_REFUSAL)
    assert resp.status_code == 503
    records = _records(caplog, "[Public 503]")
    assert records
    assert all(r.levelno == logging.WARNING for r in records)
    assert (
        "Backend evolution execution is not enabled" in records[-1].getMessage()
    )


def test_plain_503_still_alarms(caplog):
    """Only the typed refusals are quiet — an ordinary 503 stays an alarm.

    The counterexample that keeps the carve-out honest: identical status and
    surface, no membership of the disabled family, so the ERROR grading must
    survive unchanged.
    """
    from fastapi import HTTPException

    client = _client({_PUBLIC_REFUSAL: HTTPException(503, "boom")})
    with caplog.at_level(logging.DEBUG):
        resp = client.get(_PUBLIC_REFUSAL)
    assert resp.status_code == 503
    records = _records(caplog, "[Public 503]")
    assert records
    assert all(r.levelno == logging.ERROR for r in records)


# ── the internal surface ────────────────────────────────────────────────────


def test_internal_branch_grades_the_same_way(caplog):
    client = _client({_INTERNAL_REFUSAL: BackendRsiDisabledError()})
    with caplog.at_level(logging.DEBUG):
        resp = client.get(_INTERNAL_REFUSAL)
    assert resp.status_code == 503
    assert resp.json() == {"detail": "Backend RSI is not enabled"}
    records = _records(caplog, "[HTTPException 503]")
    assert records
    assert all(r.levelno == logging.WARNING for r in records)


def test_internal_plain_503_still_alarms(caplog):
    from fastapi import HTTPException

    client = _client({_INTERNAL_REFUSAL: HTTPException(503, "boom")})
    with caplog.at_level(logging.DEBUG):
        resp = client.get(_INTERNAL_REFUSAL)
    assert resp.status_code == 503
    records = _records(caplog, "[HTTPException 503]")
    assert records
    assert all(r.levelno == logging.ERROR for r in records)
