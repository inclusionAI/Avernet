"""Integration: /admin endpoints issue usable credentials end-to-end."""

from __future__ import annotations

import jwt
import pytest
from httpx import ASGITransport, AsyncClient

from gateway.community.adapters.web.app import create_app
from gateway.community.bootstrap import get_container
from gateway.community.core.access_key import AccessKeyRepository
from gateway.community.core.app import APIKeyGenerator, AppRepository, AppRow
from gateway.community.spi.auth import AuthenticatedUser, AuthError

# Access keys are signed with the gateway's principal signing key, so these
# tests provision one the way a deployment does. They previously decoded with
# the plugin's committed dev fallback; that fallback is gone, because minting
# access-key tokens under a key published in the source tree means anyone
# holding the source can mint them too. (App registration no longer signs
# anything — it mints a random API key and stores only its hash.)
_TEST_KEY = "integration-test-shared-secret-32b!!"


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provision the key before ``create_app()``; the community resolver reads
    ``{NAME}`` directly from the environment (``configs/application.yaml``)."""
    monkeypatch.setenv("principal_signing_key", _TEST_KEY)


@pytest.fixture(autouse=True)
def _schema_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable schema creation before ``create_app()``.

    The community default leaves ``create_schema`` / ``seed_data`` false
    (matching BaaS); the ``e2e-sqlite`` overlay flips them on so these DB-write
    tests get a freshly provisioned in-memory schema. The process-global
    container is reset so each test re-bootstraps against the overlay.
    """
    import gateway.community.bootstrap as bootstrap_mod

    bootstrap_mod._container = None
    monkeypatch.setenv("SOFAPY_CONFIG_OVERLAY", "e2e-sqlite")


@pytest.fixture(autouse=True)
def _local_login(monkeypatch: pytest.MonkeyPatch) -> None:
    """App registration needs a login user; the stub supplies one only where
    ``SERVER_ENV`` is local, dev or test (``bootstrap/_login.py``)."""
    monkeypatch.setenv("SERVER_ENV", "test")


def _app_rows() -> list[AppRow]:
    db = get_container().plugins().database()
    with db.orm_session() as session:
        rows = list(session.query(AppRow).all())
        session.expunge_all()
        return rows


async def test_issue_access_key_via_http() -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/access-keys",
            json={
                "access_key": "ak-http",
                "tenant": "t",
                "expire_at": "2027-01-01T00:00:00",
                "creator": "admin",
            },
        )
    assert resp.status_code == 201
    body = resp.json()
    assert body["access_key"] == "ak-http"
    assert body["tenant"] == "t"
    token = body["token"]

    decoded = jwt.decode(token, _TEST_KEY, algorithms=["HS256"])
    assert decoded["typ"] == "access_key"
    assert decoded["sub"] == "ak-http"

    rec = await AccessKeyRepository(
        get_container().plugins().database()
    ).find_access_key_by_token(token)
    assert rec is not None
    assert rec.access_key == "ak-http"


async def test_register_app_via_http() -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/apps",
            json={
                "app_name": "Http App",
                "owners": "org-1",
                "app_type": "assistant",
                "tenant": "t",
                "creator": "admin",
            },
        )
    assert resp.status_code == 201
    body = resp.json()
    assert isinstance(body["id"], int)
    assert body["app_name"] == "Http App"
    assert body["tenant"] == "t"
    # The stub login's display name, not the ``owners`` the client sent.
    assert body["owners"] == "Bare User"
    assert body["status"] == "ACTIVE"

    # An API key, not a JWT — and the plaintext appears only in this response.
    assert "token" not in body
    api_key = body["api_key"]
    assert APIKeyGenerator.validate_format(api_key) is True

    db = get_container().plugins().database()
    with db.orm_session() as session:
        row = session.get(AppRow, body["id"])
        assert row is not None
        assert row.token is None
        assert row.owners == "Bare User"
        assert row.api_key_prefix == api_key[:8]
        assert api_key not in (row.api_key_hash or "")

    # Register → use closed loop: the returned key authenticates immediately.
    rec = await AppRepository(db).find_app_by_credential(api_key)
    assert rec is not None
    assert rec.app_name == "Http App"
    assert rec.id == body["id"]


async def test_missing_field_returns_422() -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/access-keys",
            json={"access_key": "x"},  # missing tenant + expire_at
        )
    assert resp.status_code == 422


async def test_bad_expire_at_returns_422() -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/access-keys",
            json={
                "access_key": "x",
                "tenant": "t",
                "expire_at": "not-a-date",
            },
        )
    assert resp.status_code == 422


class _BoomIssuer:
    async def issue(self, *args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")


async def test_issuance_failure_returns_500() -> None:
    app = create_app()
    app.state.access_key_issuer = _BoomIssuer()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/access-keys",
            json={
                "access_key": "x",
                "tenant": "t",
                "expire_at": "2027-01-01T00:00:00",
                "creator": "admin",
            },
        )
    assert resp.status_code == 500


@pytest.mark.parametrize("status", ["ACTIVE", "INACTIVE"])
async def test_register_app_accepts_initial_statuses(status: str) -> None:
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/apps",
            json={
                "app_name": "Status App",
                "owners": "org-1",
                "app_type": "assistant",
                "tenant": "t",
                "creator": "admin",
                "status": status,
            },
        )
    assert resp.status_code == 201
    assert resp.json()["status"] == status


@pytest.mark.parametrize("status", ["REVOKED", "active", "Active", "ENABLED", ""])
async def test_register_app_rejects_unusable_statuses(status: str) -> None:
    """A status the lookup will not match must not mint a dead credential.

    Authentication compares against "ACTIVE" exactly, so a casing typo would
    otherwise return 201 with a key that can never authenticate. REVOKED is
    refused for the same reason — it is a transition, not an initial state.
    """
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/admin/apps",
            json={
                "app_name": "Bad Status App",
                "owners": "org-1",
                "app_type": "assistant",
                "tenant": "t",
                "creator": "admin",
                "status": status,
            },
        )
    assert resp.status_code == 422


_APP_BODY = {
    "app_name": "Refused App",
    "owners": "org-1",
    "app_type": "assistant",
    "tenant": "t",
    "creator": "admin",
}


@pytest.mark.parametrize("server_env", [None, "", "prod", "prepub", "staging"])
async def test_register_app_refuses_the_stub_login_outside_local_envs(
    server_env: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default ``plugins.auth: stub`` authenticates nobody, so outside a
    local environment — or with no ``SERVER_ENV`` at all — it names no caller."""
    if server_env is None:
        monkeypatch.delenv("SERVER_ENV", raising=False)
    else:
        monkeypatch.setenv("SERVER_ENV", server_env)
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/admin/apps", json=_APP_BODY)

    assert resp.status_code == 503
    assert resp.json()["code"] == 503002
    assert server_env is None or server_env == "" or server_env not in resp.text
    assert _app_rows() == []


class _ScriptedLogin:
    def __init__(self, outcome: AuthenticatedUser | Exception) -> None:
        self._outcome = outcome

    async def get_login_user(
        self, cookie: str | None = None, referer: str | None = None
    ) -> AuthenticatedUser:
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        (AuthError("no session"), 401, 401001),
        (RuntimeError("identity backend down"), 503, 503001),
        (AuthenticatedUser(id="u-1", username="ada", display_name="  "), 403, 403001),
        (AuthenticatedUser(id="u-1", username="ada"), 403, 403001),
    ],
    ids=["not-logged-in", "lookup-failed", "blank-display-name", "no-display-name"],
)
async def test_register_app_refusals_leave_the_table_empty(
    outcome: AuthenticatedUser | Exception, status: int, code: int
) -> None:
    """Every login refusal is answered before anything reaches the database."""
    app = create_app()
    app.state.login_plugin_provider = lambda: _ScriptedLogin(outcome)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/admin/apps", json=_APP_BODY)

    assert resp.status_code == status
    assert resp.json()["code"] == code
    assert _app_rows() == []


async def test_register_app_stores_a_real_plugins_display_name() -> None:
    app = create_app()
    user = AuthenticatedUser(id="u-1", username="ada", display_name="Ada Lovelace")
    app.state.login_plugin_provider = lambda: _ScriptedLogin(user)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/admin/apps", json=_APP_BODY)

    assert resp.status_code == 201
    assert resp.json()["owners"] == "Ada Lovelace"
    assert [row.owners for row in _app_rows()] == ["Ada Lovelace"]
