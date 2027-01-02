"""A raw ``httpx.HTTPStatusError`` maps to the 502 upstream family.

The public identity/resources routes traverse ``DeviceFileSystem``
implementations that deliberately re-raise non-device-404 upstream statuses
(``BaasDeviceFileSystem.read_file`` keeps only the device's own 404 as
``None``, per the absence-is-empty-content contract). No service translates
those statuses into domain errors on the way up, so an upstream outage used
to surface as 500 ``[Unhandled exception]`` (CDO noise) while sibling routes
with translated errors answered their mapped 502s.

The ``httpx.RequestError`` half of the family (read timeouts, dropped
connections — the device/engine call never answered at all) escapes the same
way, because the fs layer deliberately re-raises raw transport errors too;
the registered symptom is a timed-out resource listing.

These tests pin both entry points that share ``ENVELOPE_ERRORS``:

- the app-level catch-all (``_unhandled_exception_handler``), which backs every
  error that escaped the decorator — raised inside a dependency or handler;
- the ``@envelope_errors`` decorator, which maps errors raised inside the
  handler itself (the identity route's actual path).
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient


def _status_error(status: int) -> httpx.HTTPStatusError:
    """A realistic escapee: an upstream HTTP call answered a non-2xx status."""
    request = httpx.Request("POST", "https://baas.internal/api/file/read")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"Server error '{status}' for url 'https://baas.internal/api/file/read'",
        request=request,
        response=response,
    )


def _build_catchall_app(upstream_status: int) -> FastAPI:
    # Mirror the prod handler wiring exactly — import the catch-all from
    # api.app so test and prod stay in sync (same pattern as
    # tests/community/api/test_domain_error_handler.py).
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/identity")
    async def raise_status_error(bot_id: str):
        raise _status_error(upstream_status)

    return app


def _catchall_client(upstream_status: int) -> TestClient:
    # raise_server_exceptions=False so the catch-all Exception handler is
    # actually exercised instead of TestClient re-raising the error.
    return TestClient(
        _build_catchall_app(upstream_status), raise_server_exceptions=False
    )


def _build_decorator_app() -> FastAPI:
    from agentclaw.community.adapters.http.openapi_v1.error_decorator import (
        envelope_errors,
    )

    app = FastAPI()

    @app.get("/openapi/v1/bots/{bot_id}/identity")
    @envelope_errors
    async def handler(bot_id: str, request: Request) -> object:
        # The wire type is the envelope's model; the error path never returns.
        raise _status_error(504)

    return app


@pytest.fixture(scope="module")
def decorator_client():
    return TestClient(
        _build_decorator_app(), raise_server_exceptions=False
    )


# The mapping is by exception *type*, not by upstream status: every
# non-2xx answer that no service translated on the way up lands on the same
# fixed 502. A 404 belongs on the list because the device layer consumes only
# *device-level* 404s (absence is empty content); a 404 that still escapes —
# e.g. a desktop proxy routing failure the layer must keep observable — says
# "the bot/device is gone", which is an upstream unavailability too. Upstream
# detail never reaches the wire: the message is fixed by the table entry.
@pytest.mark.parametrize("upstream_status", [401, 403, 404, 502, 503, 504])
def test_catchall_maps_upstream_status_error_to_502_envelope(upstream_status):
    client = _catchall_client(upstream_status)
    resp = client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 502
    assert resp.json() == {
        "code": 502000,
        "message": "Upstream service error",
        "data": None,
        "request_id": "",
    }


def test_catchall_logs_mapped_502_with_traceback(caplog):
    client = _catchall_client(502)
    with caplog.at_level("ERROR"):
        resp = client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 502
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "[Public 502]" in message and "HTTPStatusError" in message
        for message in messages
    )


def test_decorator_maps_upstream_status_error_to_502_envelope(decorator_client):
    resp = decorator_client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 502
    assert resp.json() == {
        "code": 502000,
        "message": "Upstream service error",
        "data": None,
        "request_id": "",
    }


def test_decorator_logs_mapped_502_with_traceback(decorator_client, caplog):
    with caplog.at_level("ERROR"):
        resp = decorator_client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 502
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "[Public 502]" in message and "HTTPStatusError" in message
        for message in messages
    )


def test_internal_api_keeps_detail_shape_for_untranslated_error():
    # ``_uses_envelope_contract`` narrows to the public surface: an internal
    # ``/api`` route never consults the public table (``_public_mapped_error``
    # returns ``None`` there), so its legacy ``{"detail": ...}`` 500 is
    # untouched by the new entry — internal clients' wire format is stable.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/api/internal/probe")
    async def raise_status_error():
        raise _status_error(502)

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/internal/probe")
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal Server Error"}


def _build_classified_verdict_app() -> FastAPI:
    # The device layer's classified "path exists but is a file" verdict — same
    # prod handler wiring as the tests above, answering the caller's mistake.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathIsNotDirectoryError,
    )

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/resources/archive")
    async def raise_classified_verdict(bot_id: str):
        raise DevicePathIsNotDirectoryError(
            "Path is not a directory: /workspace/notes/data.json"
        )

    return app


def test_catchall_maps_classified_non_directory_verdict_to_400_envelope():
    client = TestClient(_build_classified_verdict_app(), raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/resources/archive")
    assert resp.status_code == 400
    assert resp.json() == {
        "code": 400000,
        "message": "Path is not a directory",
        "data": None,
        "request_id": "",
    }


def _build_classified_forbidden_verdict_app() -> FastAPI:
    # The device layer's classified "you may not list this path" verdict (the
    # engine's HTTP 403) — the 403 sibling of the 400 above. Same prod handler
    # wiring; the public table must give it a fixed-message 403, never the raw
    # status that used to land in the 502 "upstream outage" family.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathForbiddenError,
    )

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/resources/search")
    async def raise_classified_forbidden(bot_id: str):
        raise DevicePathForbiddenError(
            "Listing denied by the engine: /workspace/config"
        )

    return app


def test_catchall_maps_classified_forbidden_verdict_to_403_envelope():
    client = TestClient(
        _build_classified_forbidden_verdict_app(), raise_server_exceptions=False
    )
    resp = client.get("/openapi/v1/bots/b/resources/search")
    assert resp.status_code == 403
    assert resp.json() == {
        "code": 403000,
        "message": "Path is not accessible",
        "data": None,
        "request_id": "",
    }


def test_catchall_does_not_remap_a_bare_not_a_directory_error():
    # Only the device layer's classified verdict is mapped; a bare builtin
    # ``NotADirectoryError`` from anywhere else keeps today's 500 — e.g. the
    # artifact-validation raises must not silently become public 400s.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/identity")
    async def raise_builtin(bot_id: str):
        raise NotADirectoryError("agentclaw artifact path is not a directory")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 500


def test_catchall_does_not_remap_a_bare_permission_error():
    # Mirror of the NotADirectoryError negative: ``DevicePathForbiddenError``
    # is a ``PermissionError`` subclass, but only the device layer's *classified*
    # engine-403 verdict maps to the fixed-message 403. A bare builtin
    # ``PermissionError`` from anywhere else keeps today's 500 — mapping every
    # ``PermissionError`` would silently turn unrelated OS-level denials into
    # public "path is not accessible" answers.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/identity")
    async def raise_builtin(bot_id: str):
        raise PermissionError("os-level read denied: agentclaw artifacts root")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/identity")
    assert resp.status_code == 500


# ─── Transport escapes: the ``httpx.RequestError`` half of the family ────────


def _transport_error(exc_type: type[httpx.RequestError]) -> httpx.RequestError:
    """A realistic transport escapee: the upstream call timed out or the
    connection dropped — the device/engine call never answered at all."""
    request = httpx.Request("POST", "https://baas.internal/api/file/list")
    return exc_type("private upstream detail", request=request)


def _build_transport_catchall_app(exc: Exception) -> FastAPI:
    # Same prod wiring as the status-error tests above — only the escapee's
    # type differs, so any divergence in mapping is attributable to the entry.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/resources")
    async def raise_transport_error(bot_id: str):
        raise exc

    return app


# The transport entry is by exception type, not by transport kind: a read
# timeout, a connect timeout and a refused connection are all "the upstream
# call never answered", so they land on the same fixed 502. Upstream detail
# (which URL, how long it waited) never reaches the wire.
@pytest.mark.parametrize(
    "exc_type", [httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError]
)
def test_catchall_maps_upstream_transport_error_to_502_envelope(exc_type):
    client = TestClient(
        _build_transport_catchall_app(_transport_error(exc_type)),
        raise_server_exceptions=False,
    )
    resp = client.get("/openapi/v1/bots/b/resources")
    assert resp.status_code == 502
    assert resp.json() == {
        "code": 502000,
        "message": "Upstream service error",
        "data": None,
        "request_id": "",
    }


def test_catchall_logs_mapped_502_for_read_timeout_with_traceback(caplog):
    # The classification is only honest if the operator can still see it was a
    # transport timeout — same "mapped but logged with traceback" contract the
    # status entry keeps.
    client = TestClient(
        _build_transport_catchall_app(_transport_error(httpx.ReadTimeout)),
        raise_server_exceptions=False,
    )
    with caplog.at_level("ERROR"):
        resp = client.get("/openapi/v1/bots/b/resources")
    assert resp.status_code == 502
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "[Public 502]" in message and "ReadTimeout" in message
        for message in messages
    )
    assert any(record.exc_info for record in caplog.records)


def test_decorator_maps_upstream_read_timeout_to_502_envelope():
    # The handler-side entry point (@envelope_errors) shares the table, so a
    # timeout raised *inside* the handler maps the same as one that escapes to
    # the catch-all.
    from agentclaw.community.adapters.http.openapi_v1.error_decorator import (
        envelope_errors,
    )

    app = FastAPI()

    @app.get("/openapi/v1/bots/{bot_id}/resources")
    @envelope_errors
    async def handler(bot_id: str, request: Request) -> object:
        raise _transport_error(httpx.ReadTimeout)

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/resources")
    assert resp.status_code == 502
    assert resp.json() == {
        "code": 502000,
        "message": "Upstream service error",
        "data": None,
        "request_id": "",
    }


def test_catchall_maps_read_timeout_raised_in_dependency_to_502():
    # A dependency raises *before* the handler runs, so @envelope_errors never
    # sees the exception — the app-level catch-all is the only entry point that
    # can map it, and it consults the same table.
    from fastapi import Depends

    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    async def _raise_timeout() -> None:
        raise _transport_error(httpx.ReadTimeout)

    @app.get("/openapi/v1/bots/{bot_id}/resources")
    async def resource_list(bot_id: str, _t: None = Depends(_raise_timeout)) -> object:
        return {}

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/resources")
    assert resp.status_code == 502
    assert resp.json() == {
        "code": 502000,
        "message": "Upstream service error",
        "data": None,
        "request_id": "",
    }


def test_internal_api_keeps_detail_shape_for_untranslated_timeout():
    # The entry is scoped by ``_uses_envelope_contract``: an internal ``/api``
    # route raising the same transport error keeps its legacy ``{"detail"}``
    # 500 — internal clients' wire format is stable, mirroring the status
    # entry's negative case.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/api/internal/probe")
    async def raise_timeout():
        raise _transport_error(httpx.ReadTimeout)

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/internal/probe")
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal Server Error"}


def test_catchall_keeps_unrelated_exception_unmapped():
    # The transport entry matches by exception family, not by "anything went
    # wrong upstream-ish": an unrelated builtin stays on the unmapped 500
    # envelope, so the entry cannot silently swallow genuine bugs.
    from agentclaw.community.adapters.http.app import _unhandled_exception_handler

    app = FastAPI()
    app.add_exception_handler(Exception, _unhandled_exception_handler)

    @app.get("/openapi/v1/bots/{bot_id}/resources")
    async def raise_builtin(bot_id: str):
        raise ValueError("agentclaw artifact content is malformed")

    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/openapi/v1/bots/b/resources")
    assert resp.status_code == 500
    assert resp.json() == {
        "code": 500000,
        "message": "Internal Server Error",
        "data": None,
        "request_id": "",
    }


def test_envelope_table_covers_transport_error_family():
    # Class-level pin beside the behavioral ones: the table itself holds the
    # transport half of the httpx family, as its own entry (an entry keyed on
    # ``httpx.HTTPError`` would read as covering both halves while
    # ``HTTPStatusError``'s specific leaf behavior stays separately owned).
    from agentclaw.community.adapters.http.openapi_v1.responses import (
        ENVELOPE_ERRORS,
    )

    assert ENVELOPE_ERRORS[httpx.HTTPStatusError] == (502, "Upstream service error")
    assert ENVELOPE_ERRORS[httpx.RequestError] == (502, "Upstream service error")
