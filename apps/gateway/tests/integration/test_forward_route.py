"""Integration tests for the catch-all forwarding entrypoint.

Wires the real streaming ``HttpxForwarder`` against a stub upstream ASGI app, a
``DomainMap``, and a fake authenticator, then drives it through ``TestClient``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from httpx import AsyncClient

from gateway.community.adapters.web._cors import install_cors
from gateway.community.adapters.web._forward import (
    _ALL_METHODS,
    _PRINCIPAL_HEADER,
    _request_body,
    forward_request,
)
from gateway.community.adapters.web.app import create_app
from gateway.community.bootstrap._principal_signer import build_principal_signer
from gateway.community.config import ConfigLoader, CorsConfig, UserConfig
from gateway.community.core.forwarding import DomainMap
from gateway.community.plugins.forwarder.httpx import HttpxForwarder
from gateway.community.plugins.secret_resolver.community import CommunitySecretResolver
from gateway.community.spi.auth import AuthenticatedUser, AuthError
from gateway.community.spi.authn import PrincipalType, UserPrincipal
from gateway.community.spi.forwarder import ForwardRequest

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


# The gateway signs every forwarded identity, and there is no fallback key, so
# a test that forwards has to provision one exactly as a deployment does: the
# community resolver reads ``{NAME}`` directly from the environment.
_TEST_KEY = "integration-test-shared-secret-32b!!"


@pytest.fixture(autouse=True)
def _signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("principal_signing_key", _TEST_KEY)


def _load_user_config() -> UserConfig:
    return ConfigLoader.load().user_config


def _build_signer():
    uc = _load_user_config()
    return build_principal_signer(
        user_config=uc,
        secret_resolver=CommunitySecretResolver(),
    )


async def _stub_upstream(scope: Scope, receive: Receive, send: Send) -> None:
    body = b""
    more = True
    while more:
        msg = await receive()
        body += msg.get("body", b"")
        more = msg.get("more_body", False)

    path, method = scope["path"], scope["method"]
    if path == "/openapi/v1/bots" and method == "GET":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"set-cookie", b"session=1"),
                    (b"set-cookie", b"csrf=2"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b'{"code":200000}'})
    elif path == "/openapi/v1/bots/cors" and method == "GET":
        # An upstream that is also reachable directly answers CORS for its own
        # origin pairs. Those headers must not travel back through the gateway.
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"access-control-allow-origin", b"https://upstream.example.com"),
                    (b"access-control-allow-credentials", b"true"),
                    (b"access-control-expose-headers", b"X-Upstream"),
                    (b"x-upstream", b"kept"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b'{"code":200000}'})
    elif path == "/openapi/v1/bots/sse" and method == "GET":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"text/event-stream")],
            }
        )
        await send(
            {"type": "http.response.body", "body": b"data: 1\n\n", "more_body": True}
        )
        await send({"type": "http.response.body", "body": b"data: 2\n\n"})
    elif path == "/openapi/v1/bots/upload" and method in {"POST", "PUT", "PATCH"}:
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/octet-stream")],
            }
        )
        await send({"type": "http.response.body", "body": body})
    elif path == "/openapi/v1/collaboration/bots/mine" and method == "GET":
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"source":"bcs"}'})
    elif (
        path == "/openapi/v1/collaboration/groups/group-1/participants/member-1"
        and method == "PATCH"
    ):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/octet-stream")],
            }
        )
        await send({"type": "http.response.body", "body": body})
    else:
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"upstream 404"})


class _FakeAuth:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail = False
        self.principals: dict = {}

    async def authenticate(self, method: str, path: str, bundle: object) -> dict:
        self.calls.append((method, path))
        if self.fail:
            raise AuthError("unauthorized")
        return dict(self.principals)


class _FailingRequestStream:
    def __init__(self) -> None:
        self.closed = False

    def __aiter__(self) -> _FailingRequestStream:
        return self

    async def __anext__(self) -> bytes:
        raise RuntimeError("client disconnected")

    async def aclose(self) -> None:
        self.closed = True


class _RequestWithStream:
    def __init__(self, stream: _FailingRequestStream) -> None:
        self._stream = stream

    def stream(self) -> _FailingRequestStream:
        return self._stream


class _CapturingForwarder:
    class _Upstream:
        def __init__(self) -> None:
            self.status_code = 200
            self.headers = []
            self.body = self
            self._sent = False

        def __aiter__(self) -> _CapturingForwarder._Upstream:
            return self

        async def __anext__(self) -> bytes:
            if self._sent:
                raise StopAsyncIteration
            self._sent = True
            return b"{}"

    def __init__(self) -> None:
        self.captured: ForwardRequest | None = None

    @asynccontextmanager
    async def forward(self, request: ForwardRequest) -> AsyncIterator[object]:
        self.captured = request
        yield self._Upstream()


class _EntryFailureForwarder:
    def __init__(self, error: BaseException) -> None:
        self._error = error
        self.request: ForwardRequest | None = None

    @asynccontextmanager
    async def forward(self, request: ForwardRequest) -> AsyncIterator[None]:
        self.request = request
        raise self._error
        yield


def _build(
    upstream_app: Callable[[Scope, Receive, Send], Awaitable[None]] = _stub_upstream,
    *,
    upstreams: dict | None = None,
    variables: dict | None = None,
) -> tuple[FastAPI, _FakeAuth]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=upstream_app))  # type: ignore[arg-type]

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await client.aclose()

    app = FastAPI(lifespan=lifespan)
    if upstreams is None:
        upstreams = {
            "domains": {
                "bots": {"server": "up"},
                "collaboration": {"server": "bcs"},
            },
            "servers": {
                "up": {"base_url": "http://upstream"},
                "bcs": {"base_url": "http://upstream"},
            },
        }
    app.state.domain_map = DomainMap.from_config(upstreams, variables=variables or {})
    app.state.forwarder = HttpxForwarder(client=client)
    auth = _FakeAuth()
    app.state.authenticator = auth
    app.state.principal_signer = _build_signer()
    app.add_api_route("/{full_path:path}", forward_request, methods=_ALL_METHODS)
    return app, auth


def _owner_principals() -> dict:
    return {
        PrincipalType.USER: UserPrincipal(
            subject=AuthenticatedUser(id="owner-1", username="owner")
        )
    }


def _assert_signed_owner(headers: list[bytes], *, audience: str) -> None:
    import jwt

    assert len(headers) == 1
    token = headers[0].decode()
    assert token != "forged-by-caller"
    decoded = jwt.decode(
        token, _TEST_KEY, algorithms=["HS256"], audience=audience, issuer="gateway"
    )
    assert decoded["principals"][0]["subject"]["id"] == "owner-1"


def test_public_group_conflict_body_is_preserved():
    body = b'{"code":40900,"data":{"error_code":"non_public_participant","details":{"blocking_bot_ids":["d"]}}}'

    async def upstream(scope: Scope, receive: Receive, send: Send) -> None:
        assert scope["method"] == "PATCH"
        assert scope["path"] == "/openapi/v1/collaboration/groups/g"
        await send(
            {
                "type": "http.response.start",
                "status": 409,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": body})

    app, _ = _build(upstream)
    with TestClient(app) as c:
        r = c.patch("/openapi/v1/collaboration/groups/g", json={"visibility": "public"})
    assert r.status_code == 409 and r.content == body


def test_policy_get_and_patch_forward_a_signed_identity_and_verbatim_request() -> None:
    """The independent /policy routes go to BCS, signed, with one request each."""
    requests: list[dict] = []

    async def upstream(scope: Scope, receive: Receive, send: Send) -> None:
        body = b""
        message = await receive()
        while True:
            body += message.get("body", b"")
            if not message.get("more_body", False):
                break
            message = await receive()
        requests.append(
            {
                "method": scope["method"],
                "path": scope["path"],
                "body": body,
                "principal_headers": [
                    value
                    for key, value in scope["headers"]
                    if key.lower() == b"x-avernet-principal"
                ],
            }
        )
        headers = [(b"content-type", b"application/json")]
        if scope["method"] == "GET":
            headers.append((b"cache-control", b"no-store"))
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": b'{"code":20000}'})

    app, auth = _build(upstream)
    auth.principals = _owner_principals()
    path = "/openapi/v1/collaboration/bots/bot-1/policy"
    payload = b'{"allow_public_workflow_usage":true}'

    with TestClient(app) as client:
        get_response = client.get(path, headers={_PRINCIPAL_HEADER: "forged-by-caller"})
        patch_response = client.patch(
            path,
            content=payload,
            headers={_PRINCIPAL_HEADER: "forged-by-caller"},
        )

    assert get_response.status_code == 200
    assert get_response.headers["cache-control"] == "no-store"
    assert patch_response.status_code == 200
    assert len(requests) == 2
    get_request, patch_request = requests
    assert (get_request["method"], get_request["path"]) == ("GET", path)
    assert get_request["body"] == b""
    assert (patch_request["method"], patch_request["path"]) == ("PATCH", path)
    assert patch_request["body"] == payload
    assert [request["method"] for request in requests].count("GET") == 1
    assert [request["method"] for request in requests].count("PATCH") == 1
    for request in requests:
        _assert_signed_owner(request["principal_headers"], audience="bcs")


def test_public_publish_route_stays_on_the_backend_with_real_config() -> None:
    """The pre-existing /public leaf is still the backend's, not BCS's.

    Asserted against the shipped ``configs/application.yaml``: the simplified
    domain table in ``_build`` has no ``collaboration-publish`` carve-out, so it
    could not tell whether the real config still routes this path to the
    backend.
    """
    import jwt
    import yaml

    root = Path(__file__).resolve().parents[2] / "configs"
    config = yaml.safe_load((root / "application.yaml").read_text())
    app, auth = _build(
        upstreams=config["user_config"]["upstreams"],
        variables=config["user_config"]["upstream_vars"],
    )
    forwarder = _CapturingForwarder()
    app.state.forwarder = forwarder
    auth.principals = _owner_principals()
    path = "/openapi/v1/collaboration/bots/bot-1/public"

    with TestClient(app) as client:
        response = client.post(path, headers={_PRINCIPAL_HEADER: "forged-by-caller"})

    assert response.status_code == 200
    captured = forwarder.captured
    assert captured is not None
    assert captured.method == "POST"
    url = urlsplit(captured.url)
    assert url.path == path
    # backend listens on 127.0.0.1:8888 in the single-box values; BCS on 21000.
    assert (url.hostname, url.port) == ("127.0.0.1", 8888)
    token = captured.headers[_PRINCIPAL_HEADER]
    assert token != "forged-by-caller"
    decoded = jwt.decode(
        token, _TEST_KEY, algorithms=["HS256"], audience="backend", issuer="gateway"
    )
    assert decoded["principals"][0]["subject"]["id"] == "owner-1"


def test_unknown_domain_returns_404_without_auth() -> None:
    app, auth = _build()
    with TestClient(app) as client:
        resp = client.get("/openapi/v1/unknown/thing")
    assert resp.status_code == 404
    assert resp.json()["code"] == 404001
    assert auth.calls == []  # domain denied before auth


def test_auth_failure_returns_401_before_forward() -> None:
    app, auth = _build()
    auth.fail = True
    with TestClient(app) as client:
        resp = client.get("/openapi/v1/bots")
    assert resp.status_code == 401
    assert resp.json()["code"] == 401001


async def test_auth_failure_does_not_consume_request_body() -> None:
    body_consumed = False

    async def body() -> AsyncIterator[bytes]:
        nonlocal body_consumed
        body_consumed = True
        yield b"must-not-be-read"

    app, auth = _build()
    auth.fail = True
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        response = await client.post("/openapi/v1/bots/upload", content=body())

    assert response.status_code == 401
    assert not body_consumed


async def test_request_body_read_failure_closes_source_and_propagates() -> None:
    stream = _FailingRequestStream()
    request = cast(Request, _RequestWithStream(stream))

    with pytest.raises(RuntimeError, match="client disconnected"):
        await _request_body(request)

    assert stream.closed


async def test_forwarder_entry_failure_closes_body_before_returning_502() -> None:
    forwarder = _EntryFailureForwarder(RuntimeError("upstream unavailable"))
    app, _ = _build()
    app.state.forwarder = forwarder
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        response = await client.post(
            "/openapi/v1/bots/upload", content=b"raw-bytes-payload"
        )

    assert response.status_code == 502
    assert response.json()["code"] == 502001
    assert forwarder.request is not None
    assert forwarder.request.body is not None
    with pytest.raises(StopAsyncIteration):
        await anext(forwarder.request.body)


async def test_forwarder_entry_cancellation_closes_body_and_propagates() -> None:
    forwarder = _EntryFailureForwarder(asyncio.CancelledError())
    app, _ = _build()
    app.state.forwarder = forwarder
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        with pytest.raises(asyncio.CancelledError):
            await client.post("/openapi/v1/bots/upload", content=b"raw-bytes-payload")

    assert forwarder.request is not None
    assert forwarder.request.body is not None
    with pytest.raises(StopAsyncIteration):
        await anext(forwarder.request.body)


def test_successful_forward_streams_body_and_preserves_cookies() -> None:
    app, _ = _build()
    with TestClient(app) as client:
        resp = client.get("/openapi/v1/bots")
    assert resp.status_code == 200
    assert resp.json() == {"code": 200000}
    assert resp.headers.get_list("set-cookie") == ["session=1", "csrf=2"]


def test_upstream_cors_headers_are_not_relayed() -> None:
    """The edge owns CORS, so an upstream's own headers stop at the gateway.

    Two ``Access-Control-Allow-Origin`` values in one response are rejected by a
    browser exactly as none are, and the upstream's value names an origin pair
    the edge never agreed to.
    """
    app, _ = _build()
    install_cors(app, CorsConfig(allow_origins=["https://frontend.example.com"]))
    with TestClient(app) as client:
        resp = client.get(
            "/openapi/v1/bots/cors",
            headers={"Origin": "https://frontend.example.com"},
        )

    assert resp.status_code == 200
    assert resp.headers.get_list("access-control-allow-origin") == [
        "https://frontend.example.com"
    ]
    assert "X-Upstream" not in resp.headers.get("access-control-expose-headers", "")
    # Only the CORS headers are dropped; the rest of the response is verbatim.
    assert resp.headers["x-upstream"] == "kept"
    assert resp.json() == {"code": 200000}


def test_preflight_is_answered_before_the_authenticator_runs() -> None:
    """A preflight carries no credential, so it must not reach auth at all."""
    app, auth = _build()
    auth.fail = True  # any request that reaches the authenticator is refused
    install_cors(app, CorsConfig(allow_origins=["https://frontend.example.com"]))
    with TestClient(app) as client:
        resp = client.options(
            "/openapi/v1/bots",
            headers={
                "Origin": "https://frontend.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )

    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == "https://frontend.example.com"
    assert auth.calls == []


def test_sse_streaming_forward() -> None:
    app, _ = _build()
    with TestClient(app) as client:
        resp = client.get("/openapi/v1/bots/sse")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/event-stream"
    assert resp.text == "data: 1\n\ndata: 2\n\n"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH"])
def test_upload_body_forwarded_verbatim(method: str) -> None:
    app, _ = _build()
    with TestClient(app) as client:
        resp = client.request(
            method, "/openapi/v1/bots/upload", content=b"raw-bytes-payload"
        )
    assert resp.status_code == 200
    assert resp.content == b"raw-bytes-payload"


async def test_upload_reaches_upstream_before_complete_body_arrives() -> None:
    first_chunk_seen = asyncio.Event()
    release_second_chunk = asyncio.Event()
    seen_body = bytearray()

    async def upstream(scope: Scope, receive: Receive, send: Send) -> None:
        message = await receive()
        seen_body.extend(message.get("body", b""))
        first_chunk_seen.set()
        while message.get("more_body", False):
            message = await receive()
            seen_body.extend(message.get("body", b""))
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": bytes(seen_body)})

    async def client_body() -> AsyncIterator[bytes]:
        yield b"first-"
        await release_second_chunk.wait()
        yield b"second"

    app, _ = _build(upstream)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://gateway"
    ) as client:
        request = asyncio.create_task(
            client.post("/openapi/v1/bots/upload", content=client_body())
        )
        try:
            await asyncio.wait_for(first_chunk_seen.wait(), timeout=1)
        finally:
            release_second_chunk.set()
        response = await request

    assert response.status_code == 200
    assert response.content == b"first-second"


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_empty_request_body_is_forwarded_without_chunked_framing(method: str) -> None:
    seen_headers: dict[str, str] = {}

    async def upstream(scope: Scope, receive: Receive, send: Send) -> None:
        for key, value in scope["headers"]:
            seen_headers[key.decode()] = value.decode()
        while True:
            message = await receive()
            assert message.get("body", b"") == b""
            if not message.get("more_body", False):
                break
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app, _ = _build(upstream)
    with TestClient(app) as client:
        response = client.request(method, "/openapi/v1/bots/empty")

    assert response.status_code == 204
    assert "transfer-encoding" not in seen_headers


def test_collaboration_get_forwards_the_verbatim_path() -> None:
    app, _ = _build()
    with TestClient(app) as client:
        resp = client.get("/openapi/v1/collaboration/bots/mine")
    assert resp.status_code == 200
    assert resp.json() == {"source": "bcs"}


def test_collaboration_patch_forwards_the_body_verbatim() -> None:
    app, _ = _build()
    payload = b'{"role":"member"}'
    with TestClient(app) as client:
        resp = client.patch(
            "/openapi/v1/collaboration/groups/group-1/participants/member-1",
            content=payload,
        )
    assert resp.status_code == 200
    assert resp.content == payload


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_auth_runs_for_known_domain(method: str) -> None:
    app, auth = _build()
    with TestClient(app) as client:
        client.request(method, "/openapi/v1/bots/upload", content=b"x")
    assert (method, "/openapi/v1/bots/upload") in auth.calls


def _test_authenticator(db):
    from gateway.community.bootstrap._authn import build_authenticator
    from gateway.community.config import UserConfig
    from gateway.community.core.access_key import AccessKeyRepository
    from gateway.community.core.app import AppRepository
    from gateway.community.core.bot import BotRepository
    from gateway.community.plugins.authn.access_key_token import AccessKeyTokenStrategy
    from gateway.community.plugins.authn.app_token import AppTokenStrategy
    from gateway.community.plugins.authn.bot_token import BotTokenStrategy
    from gateway.community.plugins.authn.google_token import GoogleUserStrategy

    return build_authenticator(
        strategies={
            "google": GoogleUserStrategy(token_header="x-avernet-google-token"),
            "bot_token": BotTokenStrategy(registry=BotRepository(db)),
            "app_token": AppTokenStrategy(registry=AppRepository(db)),
            "access_key_token": AccessKeyTokenStrategy(
                registry=AccessKeyRepository(db)
            ),
        },
        user_config=UserConfig(),
    )


def test_real_authenticator_admits_google_token_then_forwards() -> None:
    """End-to-end sanity: Authenticator + GoogleUserStrategy (MockTransport) → forward 200."""
    from gateway.community.bootstrap import initialize_database
    from gateway.community.bootstrap._authn import build_authenticator
    from gateway.community.core.authn import IdentityChain
    from gateway.community.plugins.authn.google_token import GoogleUserStrategy
    from gateway.community.plugins.database.sqlite import SqliteDatabasePlugin
    from gateway.community.spi.authn import PrincipalType

    def _userinfo_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"sub": "g-1", "email": "a@example.com"})

    db = initialize_database(SqliteDatabasePlugin())
    authenticator = _test_authenticator(db)
    # Swap the USER chain to a MockTransport google so no real network call.
    authenticator.strategies[PrincipalType.USER] = IdentityChain(
        PrincipalType.USER,
        (
            GoogleUserStrategy(
                token_header="x-avernet-google-token",
                transport=httpx.MockTransport(_userinfo_handler),
            ),
        ),
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=_stub_upstream))  # type: ignore[arg-type]

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await client.aclose()

    app = FastAPI(lifespan=lifespan)
    app.state.domain_map = DomainMap.from_config(
        {
            "domains": {"bots": {"server": "up"}},
            "servers": {"up": {"base_url": "http://upstream"}},
        },
        variables={},
    )
    app.state.forwarder = HttpxForwarder(client=client)
    app.state.authenticator = authenticator
    app.state.principal_signer = _build_signer()
    app.add_api_route("/{full_path:path}", forward_request, methods=_ALL_METHODS)

    with TestClient(app) as c:
        resp = c.get(
            "/openapi/v1/bots", headers={"x-avernet-google-token": "google-tok"}
        )
    assert resp.status_code == 200
    assert resp.json() == {"code": 200000}


def test_real_authenticator_rejects_missing_required_identity() -> None:
    """No google token + required user → 401 before forwarding."""
    from gateway.community.bootstrap import initialize_database
    from gateway.community.bootstrap._authn import build_authenticator
    from gateway.community.plugins.database.sqlite import SqliteDatabasePlugin

    db = initialize_database(SqliteDatabasePlugin())
    authenticator = _test_authenticator(db)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=_stub_upstream))  # type: ignore[arg-type]

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await client.aclose()

    app = FastAPI(lifespan=lifespan)
    app.state.domain_map = DomainMap.from_config(
        {
            "domains": {"bots": {"server": "up"}},
            "servers": {"up": {"base_url": "http://upstream"}},
        },
        variables={},
    )
    app.state.forwarder = HttpxForwarder(client=client)
    app.state.authenticator = authenticator
    app.add_api_route("/{full_path:path}", forward_request, methods=_ALL_METHODS)

    with TestClient(app) as c:  # no cookie
        resp = c.get("/openapi/v1/bots")
    assert resp.status_code == 401
    assert resp.json()["code"] == 401001


_TEST_BCS_SECRET = "integration-bcs-session-secret-32b!!"


def _real_auth_app() -> FastAPI:
    from gateway.community.bootstrap._authn import build_authenticator
    from gateway.community.plugins.authn.access_key_token import AccessKeyTokenStrategy
    from gateway.community.plugins.authn.app_token import AppTokenStrategy
    from gateway.community.plugins.authn.bot_token import BotTokenStrategy
    from gateway.community.plugins.authn.google_token import GoogleUserStrategy
    from gateway.community.plugins.authn.oauth_session import OauthSessionStrategy

    app = create_app()
    app.state.domain_map = DomainMap.from_config(
        {
            "domains": {"bots": {"server": "up"}},
            "servers": {"up": {"base_url": "http://upstream"}},
        },
        variables={},
    )
    app.state.forwarder = _CapturingForwarder()
    app.state.principal_signer = _build_signer()
    app.state.authenticator = build_authenticator(
        strategies={
            "google": GoogleUserStrategy(token_header="x-google-token"),
            "oauth_session": OauthSessionStrategy(jwt_secret=_TEST_BCS_SECRET),
            "bot_token": BotTokenStrategy(registry=None),
            "app_token": AppTokenStrategy(registry=None),
            "access_key_token": AccessKeyTokenStrategy(registry=None),
        },
        user_config=UserConfig(
            identity_strategies={"user": ["oauth_session"]},
            route_security={"/**": {"user": "required"}},
        ),
    )
    return app


async def test_forward_uses_bcs_session_cookie_to_resolve_user_principal() -> None:
    import time

    import jwt

    now = int(time.time())
    token = jwt.encode(
        {
            "sub": "bcs-user-1",
            "src": "google",
            "iat": now,
            "exp": now + 300,
        },
        _TEST_BCS_SECRET,
        algorithm="HS256",
    )

    app = _real_auth_app()
    transport = httpx.ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/openapi/v1/bots/x",
            headers={"cookie": f"bcs_session={token}"},
        )

    assert resp.status_code == 200
    forwarder = app.state.forwarder
    assert forwarder.captured is not None
    signed = forwarder.captured.headers[_PRINCIPAL_HEADER]
    decoded = jwt.decode(
        signed,
        _TEST_KEY,
        algorithms=["HS256"],
        audience="up",
        issuer="gateway",
    )
    assert decoded["principals"][0]["type"] == "user"
    assert decoded["principals"][0]["subject"]["id"] == "bcs-user-1"
