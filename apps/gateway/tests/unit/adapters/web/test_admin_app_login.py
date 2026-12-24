"""``POST /admin/apps`` records the logged-in caller's display name as ``owners``.

The route is mounted on a bare FastAPI app with a recording registrar and a
scripted ``AuthPlugin``, so each case states exactly what the plugin did and
what, if anything, reached the registrar. "Nothing written" is asserted as "the
registrar was never called": the registrar is the route's only path to storage.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.community.adapters.web._envelope import install_error_envelope
from gateway.community.adapters.web.admin import router
from gateway.community.spi.auth import AuthenticatedUser, AuthError

_BODY = {
    "app_name": "Demo",
    "app_type": "assistant",
    "tenant": "t",
    "creator": "admin",
}


class _Registrar:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def register(
        self, app_name: str, owners: str, app_type: str, tenant: str, **_: Any
    ) -> Any:
        self.calls.append((app_name, owners))
        return SimpleNamespace(
            id=1,
            app_name=app_name,
            owners=owners,
            app_type=app_type,
            tenant=tenant,
            api_key="k" * 32,
        )


class _Plugin:
    """An ``AuthPlugin`` whose lookup returns, or raises, what it was given."""

    def __init__(self, outcome: AuthenticatedUser | Exception) -> None:
        self._outcome = outcome
        self.seen: list[tuple[str | None, str | None]] = []

    async def get_login_user(
        self, cookie: str | None = None, referer: str | None = None
    ) -> AuthenticatedUser:
        self.seen.append((cookie, referer))
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


def _user(display_name: str | None) -> AuthenticatedUser:
    return AuthenticatedUser(id="u-42", username="ada", display_name=display_name)


def _client(plugin: Any) -> tuple[TestClient, _Registrar]:
    app = FastAPI()
    install_error_envelope(app)
    registrar = _Registrar()
    app.state.app_registrar = registrar
    app.state.login_plugin_provider = lambda: plugin
    app.include_router(router, prefix="/admin")
    return TestClient(app), registrar


def test_login_display_name_is_stored_as_owners() -> None:
    plugin = _Plugin(_user("Ada Lovelace"))
    client, registrar = _client(plugin)

    resp = client.post(
        "/admin/apps",
        json=_BODY,
        headers={"cookie": "session=abc", "referer": "http://console/apps"},
    )

    assert resp.status_code == 201
    assert resp.json()["owners"] == "Ada Lovelace"
    assert registrar.calls == [("Demo", "Ada Lovelace")]
    # The lookup is given the request's own cookie and referer, verbatim.
    assert plugin.seen == [("session=abc", "http://console/apps")]


def test_display_name_is_stored_without_surrounding_whitespace() -> None:
    client, registrar = _client(_Plugin(_user("  Ada Lovelace \n")))

    assert client.post("/admin/apps", json=_BODY).status_code == 201
    assert registrar.calls == [("Demo", "Ada Lovelace")]


@pytest.mark.parametrize(
    "supplied",
    ["org-1", "u-42", "", ["a", "b"], {"id": 7}, 12, None],
    ids=["text", "user-id", "empty", "list", "object", "number", "null"],
)
def test_client_supplied_owners_is_ignored(supplied: Any) -> None:
    """Whatever a client puts in ``owners`` — of any type — is never stored."""
    client, registrar = _client(_Plugin(_user("Ada Lovelace")))

    resp = client.post("/admin/apps", json={**_BODY, "owners": supplied})

    assert resp.status_code == 201
    assert resp.json()["owners"] == "Ada Lovelace"
    assert registrar.calls == [("Demo", "Ada Lovelace")]


def test_not_logged_in_is_401_and_writes_nothing() -> None:
    client, registrar = _client(_Plugin(AuthError("sso cookie expired at idp-3")))

    resp = client.post("/admin/apps", json={**_BODY, "owners": "org-1"})

    assert resp.status_code == 401
    body = resp.json()
    assert body["code"] == 401001
    assert body["message"] == "login required"
    # The plugin's own wording stays on the server.
    assert "idp-3" not in resp.text
    assert registrar.calls == []


@pytest.mark.parametrize(
    "fault",
    [
        RuntimeError("identity api http://10.0.0.7 timed out"),
        ConnectionError("identity api http://10.0.0.7 refused"),
        ValueError("identity api http://10.0.0.7 sent bad json"),
    ],
    ids=["runtime", "connection", "value"],
)
def test_failed_lookup_is_503_and_writes_nothing(
    fault: Exception, caplog: pytest.LogCaptureFixture
) -> None:
    client, registrar = _client(_Plugin(fault))

    with caplog.at_level(logging.ERROR):
        resp = client.post("/admin/apps", json={**_BODY, "owners": "org-1"})

    assert resp.status_code == 503
    body = resp.json()
    assert body["code"] == 503001
    assert body["message"] == "login lookup failed"
    assert registrar.calls == []
    # The cause is logged with its traceback and never returned.
    assert "10.0.0.7" not in resp.text
    assert any(
        record.exc_info and record.exc_info[1] is fault for record in caplog.records
    )


@pytest.mark.parametrize(
    "display_name", [None, "", "   ", "\t\n"], ids=["none", "empty", "spaces", "tabs"]
)
def test_blank_display_name_is_403_and_never_falls_back(
    display_name: str | None,
) -> None:
    """No display name means no registration — not the id or username instead."""
    client, registrar = _client(_Plugin(_user(display_name)))

    resp = client.post("/admin/apps", json={**_BODY, "owners": "org-1"})

    assert resp.status_code == 403
    assert resp.json()["code"] == 403001
    assert registrar.calls == []
    assert "u-42" not in resp.text
    assert "ada" not in resp.json()["message"]


def test_no_usable_login_provider_is_503_and_writes_nothing() -> None:
    """The composition root withheld the plugin (stub outside local/dev/test)."""
    client, registrar = _client(None)

    resp = client.post("/admin/apps", json={**_BODY, "owners": "org-1"})

    assert resp.status_code == 503
    body = resp.json()
    # Distinct from a failed lookup, so an operator can tell the two apart.
    assert body["code"] == 503002
    assert "local, dev or test" in body["message"]
    assert registrar.calls == []


def test_login_is_checked_before_the_body_is_validated() -> None:
    """An anonymous caller is not told which fields of a JSON body are wrong."""
    client, registrar = _client(_Plugin(AuthError("no cookie")))

    resp = client.post("/admin/apps", json={"status": "not-a-status"})

    assert resp.status_code == 401
    assert registrar.calls == []


def test_a_body_that_is_not_json_is_refused_before_the_login_check() -> None:
    """The one refusal that precedes login: FastAPI decodes the body before it
    resolves any dependency, so unparseable JSON is a 422 for every caller. It
    discloses only that the body did not parse, and writes nothing."""
    plugin = _Plugin(AuthError("no cookie"))
    client, registrar = _client(plugin)

    resp = client.post(
        "/admin/apps",
        content="{not json",
        headers={"content-type": "application/json"},
    )

    assert resp.status_code == 422
    assert resp.json()["message"] == "Invalid request"
    assert plugin.seen == []
    assert registrar.calls == []
