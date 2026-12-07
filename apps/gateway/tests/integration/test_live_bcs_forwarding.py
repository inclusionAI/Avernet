"""Opt-in proofs for the real Gateway-to-BCS HTTP and WebSocket boundaries."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from gateway.community.adapters.web import WebsocketsForwarder
from gateway.community.adapters.web._forward import _ALL_METHODS, forward_request
from gateway.community.adapters.web._relay_ws import forward_websocket, relay_routes
from gateway.community.core.authn import RouteSecurity
from gateway.community.core.forwarding import DomainMap
from gateway.community.plugins.forwarder.httpx import HttpxForwarder
from gateway.community.plugins.principal_signer.bare import (
    BarePrincipalSigner,
    PrincipalSignerConfig,
)
from gateway.community.spi.auth import AuthenticatedUser
from gateway.community.spi.authn import PrincipalType, UserPrincipal

pytestmark = pytest.mark.integration

DEVELOPMENT_SIGNING_KEY = (
    os.environ.get("AVERNET_SECRET_PRINCIPAL_SIGNING_KEY_VALUE")
    or "avernet-dev-signing-key-NOT-FOR-PROD"
)
LIVE_USER_ID = "gatewayliveuser"
_SESSION_WEBSOCKET_PATH = "/openapi/v1/collaboration/messages/ws"
_SHIPPED_CONFIG = Path(__file__).resolve().parents[2] / "configs" / "application.yaml"


class _ShippedRouteAuthenticator:
    """Use the shipped policy while supplying one deterministic live-test User."""

    def __init__(self) -> None:
        self._security = RouteSecurity.from_yaml(_SHIPPED_CONFIG)

    async def authenticate(
        self, method: str, path: str, credentials: object
    ) -> dict[PrincipalType, UserPrincipal]:
        requirement = self._security.resolve(method, path)
        if requirement is None:
            raise AssertionError(
                f"shipped route security has no policy for {method} {path}"
            )
        if requirement == {}:
            return {}
        return {
            PrincipalType.USER: UserPrincipal(
                subject=AuthenticatedUser(
                    id=LIVE_USER_ID,
                    username=LIVE_USER_ID,
                    tenant_id="gateway-live-test",
                ),
            )
        }


GROUP_A2A_SEND_PATH = "/api/v1/collaboration/a2a/groups/orders/message:send"
_CALLER_PARAMS_HEADER = "bcs-group-caller-params"
_CALLER_PARAMS = '{"caller":{"id":"order-service"}}'
# The extension URIs are the NORMATIVE-DOC URLs (group-caller.v1.md /
# call-metadata.v1.md): A2A-Extensions negotiates the doc URI; the
# parameter Schema $ids (the .schema.json URLs) appear only inside the
# Card declaration's params.metadataSchema.$ref.
_U = (
    "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/"
    "group-caller.v1.md"
)
_P = (
    "https://github.com/inclusionAI/Avernet/blob/dev/apps/bcs/assets/group-a2a/"
    "call-metadata.v1.md"
)


def _group_a2a_gateway(url: str) -> FastAPI:
    """The catch-all forwarder wired for the internal /api/v1 plane only.

    The shipped route-security policy resolves ``/api/v1/collaboration/a2a/**``
    as the anonymous group operation surface, so no principal is injected.
    """
    upstream = httpx.AsyncClient(timeout=10.0, trust_env=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await upstream.aclose()

    app = FastAPI(lifespan=lifespan)
    app.state.domain_map = DomainMap.from_config(
        {
            "domains": {
                "collaboration-internal": {
                    "match": "/api/v1/collaboration/**",
                    "server": "bcs",
                    "protocols": ["http"],
                }
            },
            "servers": {"bcs": {"base_url": url}},
        },
        variables={},
    )
    app.state.forwarder = HttpxForwarder(client=upstream)
    app.state.ws_forwarder = WebsocketsForwarder()
    app.state.authenticator = _ShippedRouteAuthenticator()
    app.state.principal_signer = BarePrincipalSigner(
        PrincipalSignerConfig(signing_key=DEVELOPMENT_SIGNING_KEY)
    )
    app.add_api_route("/{full_path:path}", forward_request, methods=_ALL_METHODS)
    return app


class _CountingUpstream:
    """A thread-based loopback upstream that records every request it
    receives and answers each one with the typed spec SS5 503 group body.
    A plain thread - no event loop - so it stays untouched by the
    TestClient portal's loop."""

    def __init__(self) -> None:
        import socket
        import threading

        self.received: list[str] = []
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(8)
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}"

    def __enter__(self) -> _CountingUpstream:
        import threading

        def serve() -> None:
            import socket

            while not self._stopping.is_set():
                try:
                    self._socket.settimeout(0.25)
                    connection, _ = self._socket.accept()
                except (TimeoutError, OSError):
                    continue
                with connection:
                    chunks = b""
                    while b"\r\n\r\n" not in chunks:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        chunks += chunk
                    head, _, body = chunks.partition(b"\r\n\r\n")
                    length = 0
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            length = int(line.split(b":", 1)[1].strip())
                    while len(body) < length:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        body += chunk
                    with self._lock:
                        self.received.append(
                            head.decode("utf-8", "replace")
                            + "\r\n\r\n"
                            + body.decode("utf-8", "replace")
                        )
                    canned_body = (
                        '{"error":{"code":503,"status":"UNAVAILABLE","message":'
                        '"Group execution is not configured","details":[{"@type":'
                        '"type.googleapis.com/google.rpc.ErrorInfo","reason":'
                        '"GROUP_EXECUTION_NOT_CONFIGURED","domain":"bcs.avernet.com"}]}}'
                    )
                    canned = (
                        "HTTP/1.1 503 Service Unavailable\r\n"
                        "Content-Type: application/json\r\n"
                        "Connection: close\r\n"
                        f"Content-Length: {len(canned_body.encode())}\r\n\r\n"
                        f"{canned_body}"
                    ).encode()
                    connection.sendall(canned)

        threading.Thread(target=serve, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stopping.set()
        try:
            self._socket.close()
        except OSError:
            pass

    def requests(self) -> list[str]:
        with self._lock:
            return list(self.received)


def _duplicate_pairs(same_value: bool, second_name: str) -> list[tuple[str, str]]:
    other = _CALLER_PARAMS if same_value else '{"caller":{"id":"someone-else"}}'
    return [
        ("BCS-Group-Caller-Params", _CALLER_PARAMS),
        (second_name, other),
    ]


def _live_bcs_url() -> str:
    if os.environ.get("GATEWAY_LIVE_BCS") != "1":
        pytest.skip("set GATEWAY_LIVE_BCS=1 via scripts/test_live_bcs_forwarding.sh")
    return os.environ["GATEWAY_LIVE_BCS_URL"]


def _gateway_to(url: str) -> FastAPI:
    upstream = httpx.AsyncClient(timeout=10.0, trust_env=False)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await upstream.aclose()

    app = FastAPI(lifespan=lifespan)
    app.state.domain_map = DomainMap.from_config(
        {
            "domains": {
                "collaboration": {
                    "server": "bcs",
                    "protocols": ["http", "websocket"],
                }
            },
            "servers": {"bcs": {"base_url": url}},
        },
        variables={},
    )
    app.state.forwarder = HttpxForwarder(client=upstream)
    app.state.ws_forwarder = WebsocketsForwarder()
    app.state.authenticator = _ShippedRouteAuthenticator()
    app.state.principal_signer = BarePrincipalSigner(
        PrincipalSignerConfig(signing_key=DEVELOPMENT_SIGNING_KEY)
    )
    for route in relay_routes("/openapi/v1/collaboration"):
        app.add_api_websocket_route(route, forward_websocket)
    app.add_api_route("/{full_path:path}", forward_request, methods=_ALL_METHODS)
    return app


def _prepare_live_session(url: str) -> str:
    """Arrange a real Human↔Bot DM session through BCS's legacy setup APIs."""
    identity_headers = {
        "X-Mock-User-Id": LIVE_USER_ID,
        "X-Mock-Nick-Name": "Gateway Live User",
    }
    with httpx.Client(base_url=url, timeout=10.0, trust_env=False) as bcs:
        ensure = bcs.post("/me/ensure-human", headers=identity_headers)
        assert ensure.status_code == 200, ensure.text

        registration = bcs.get("/register/token", headers=identity_headers)
        assert registration.status_code == 200, registration.text
        register_token = registration.json()["token"]

        registered = bcs.post(
            "/register",
            params={"token": register_token, "bot-name": "Gateway Live Driver"},
        )
        assert registered.status_code == 200, registered.text
        bot_id = registered.json()["bot_uuid"]

        group = bcs.post(
            "/groups",
            headers=identity_headers,
            json={
                "group_kind": "dm",
                "driver_bot": bot_id,
                "target_actor_id": bot_id,
                "participants": [{"bot_uuid": bot_id}],
            },
        )
        assert group.status_code == 200, group.text
        group_id = group.json()["id"]

        session = bcs.post(
            f"/groups/{quote(group_id, safe='')}/sessions",
            headers=identity_headers,
            json={
                "created_by": f"human_{LIVE_USER_ID}",
                "session_title": "Gateway live session",
            },
        )
        assert session.status_code == 201, session.text
        session_id = session.json()["session_id"]
        assert isinstance(session_id, str) and session_id
        return session_id


def test_gateway_forwards_signed_user_principal_to_live_bcs() -> None:
    """The real BCS V1 Router accepts Gateway's ``aud=bcs`` Principal."""
    with TestClient(_gateway_to(_live_bcs_url())) as client:
        response = client.get("/openapi/v1/collaboration/bots/mine")

    assert response.status_code == 200
    envelope = response.json()
    assert envelope["code"] == 20_000
    assert isinstance(envelope["data"], dict)


def test_gateway_issues_a_session_token_then_upgrades_the_live_bcs_websocket() -> None:
    """Cover #697 through Gateway up to connection/auth; message frames are out of scope."""
    bcs_url = _live_bcs_url()
    session_id = _prepare_live_session(bcs_url)

    with TestClient(_gateway_to(bcs_url)) as client:
        issued = client.post(
            f"/openapi/v1/collaboration/sessions/{quote(session_id, safe='')}/token"
        )

        assert issued.status_code == 200, issued.text
        assert issued.headers["cache-control"] == "no-store"
        token = issued.json()["data"]["token"]
        with client.websocket_connect(
            f"{_SESSION_WEBSOCKET_PATH}?token={quote(token, safe='')}"
        ) as websocket:
            websocket.close(1000)


# ---------------------------------------------------------------------------
# Group A2A forwarding contracts (spec SS5): duplicates of the single
# caller-parameter header are refused AT the gateway - before any dict
# construction could silently keep only one value, before authentication
# could misreport an ambiguous body as a 401, and before any upstream
# request; the list-shaped A2A-Extensions header merges its physical
# lines instead of collapsing to the last one.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "same_value", [True, False], ids=["same-value", "different-values"]
)
def test_group_a2a_duplicate_caller_params_headers_are_refused_with_zero_upstream_requests(
    same_value: bool,
) -> None:
    for second_name in ("BCS-Group-Caller-Params", "bcs-group-caller-params"):
        with _CountingUpstream() as upstream:
            with TestClient(_group_a2a_gateway(upstream.url)) as client:
                response = client.post(
                    GROUP_A2A_SEND_PATH,
                    # RAW header pairs - not a dict - so both physical lines travel.
                    headers=[
                        ("a2a-version", "1.0"),
                        ("a2a-extensions", _U),
                        *_duplicate_pairs(same_value, second_name),
                    ],
                    json={
                        "message": {"messageId": "m-1", "parts": [{"text": "检查订单"}]}
                    },
                )
                assert response.status_code == 400, response.text
                body = response.json()
                assert body["error"]["code"] == 400
                assert body["error"]["status"] == "INVALID_ARGUMENT"
                assert body["error"]["details"][0]["@type"] == (
                    "type.googleapis.com/google.rpc.ErrorInfo"
                )
                assert (
                    body["error"]["details"][0]["reason"] == "INVALID_CALL_PARAMETERS"
                )
                assert body["error"]["details"][0]["domain"] == "bcs.avernet.com"
            assert upstream.requests() == [], (
                "the ambiguous request never reached the upstream"
            )


@pytest.mark.parametrize("first", ["0.3", "1.0"])
def test_group_a2a_duplicate_versions_are_refused_before_forwarding(first: str) -> None:
    with _CountingUpstream() as upstream:
        with TestClient(_group_a2a_gateway(upstream.url)) as client:
            response = client.post(
                GROUP_A2A_SEND_PATH,
                headers=[("A2A-Version", first), ("a2a-version", "1.0")],
                json={},
            )
        assert response.status_code == 400
        error = response.json()["error"]
        assert error["status"] == "FAILED_PRECONDITION"
        assert error["details"][0]["reason"] == "VERSION_NOT_SUPPORTED"
        assert error["details"][0]["domain"] == "a2a-protocol.org"
        assert not upstream.requests()


def test_discovery_does_not_apply_the_task_version_gate() -> None:
    with _CountingUpstream() as upstream:
        with TestClient(_group_a2a_gateway(upstream.url)) as client:
            prefix = "/api/v1/collaboration/a2a/groups/orders"
            headers = [("A2A-Version", "0.3"), ("a2a-version", "1.0")]
            assert (
                client.get(
                    f"{prefix}/tasks/agent-card.json", headers=headers
                ).status_code
                == 400
            )
            assert (
                client.get(f"{prefix}/agent-card.json", headers=headers).status_code
                == 503
            )
        assert len(upstream.requests()) == 1


def test_group_a2a_task_segments_reach_the_upstream_verbatim() -> None:
    with _CountingUpstream() as upstream:
        paths = [
            f"/api/v1/collaboration/a2a/groups/orders/tasks/{segment}?historyLength=1"
            for segment in ("task%3Asubscribe", "task:subscribe", "task%3F1%23x")
        ]
        with TestClient(_group_a2a_gateway(upstream.url)) as client:
            for path in paths:
                client.get(path)
            for invalid in (
                "/api/v1/collaboration/%612a/groups/orders",
                "/api/v1/collaboration/a2a/groups/%2e%2e/orders",
            ):
                assert client.get(invalid).status_code == 400
        assert [req.split(" ")[1] for req in upstream.requests()] == paths


def test_group_a2a_list_headers_are_merged_before_forwarding() -> None:
    with _CountingUpstream() as upstream:
        with TestClient(_group_a2a_gateway(upstream.url)) as client:
            # U on the FIRST physical line and P on the second: collapsing
            # to the last line would silently drop U from the negotiation.
            response = client.post(
                GROUP_A2A_SEND_PATH,
                headers=[
                    ("a2a-version", "1.0"),
                    ("Accept", "application/json;q=0, application/a2a+json;q=0"),
                    ("accept", "*/*;q=1"),
                    ("A2A-Extensions", _U),
                    ("a2a-extensions", _P),
                ],
                json={"message": {"messageId": "m-1", "parts": [{"text": "test"}]}},
            )
        assert response.status_code == 503, response.text
        body = response.json()
        assert body["error"]["details"][0]["reason"] == "GROUP_EXECUTION_NOT_CONFIGURED"
        received = upstream.requests()
        assert len(received) == 1
        forwarded = received[0]
        assert forwarded.startswith(
            "POST /api/v1/collaboration/a2a/groups/orders/message:send "
        )
        merged_line = next(
            line
            for line in forwarded.split("\r\n")
            if line.lower().startswith("a2a-extensions:")
        )
        listed = {part.strip() for part in merged_line.split(":", 1)[1].split(",")}
        assert listed == {_U, _P}, merged_line
        accept = [
            line
            for line in forwarded.split("\r\n")
            if line.lower().startswith("accept:")
        ]
        assert len(accept) == 1
        assert (
            accept[0].split(":", 1)[1].strip()
            == "application/json;q=0, application/a2a+json;q=0,*/*;q=1"
        )
        assert "x-avernet-principal" not in forwarded.lower(), (
            "the anonymous group surface travels without a principal header"
        )
        assert "bcs-group-caller-params" not in forwarded.lower(), (
            "the send family carries its caller in request-level metadata only"
        )


def _live_group_published_call(
    extension_lines: list[tuple[str, str]],
) -> dict[str, object]:
    """A fully valid send through the live BCS: negotiated extensions,
    declared caller - a group the deployment never published answers with
    its own typed body, so any negotiation fault would be a bug."""
    with TestClient(_group_a2a_gateway(_live_bcs_url())) as client:
        response = client.post(
            GROUP_A2A_SEND_PATH,
            headers=[("a2a-version", "1.0"), *extension_lines],
            json={
                "message": {
                    "messageId": "m-live",
                    "role": "ROLE_USER",
                    "parts": [{"text": "test"}],
                },
                "metadata": {_U: {"caller": {"id": "order-service"}}},
            },
        )
    assert response.status_code != 502, "the live BCS must be reachable"
    return response.json()


def test_group_a2a_extensions_reach_the_live_bcs_not_a_negotiation_error() -> None:
    """U and P travel to the live BCS as TWO physical lines and as ONE
    comma list; both negotiate (the answer is a typed BCS group condition,
    never EXTENSION_SUPPORT_REQUIRED - the error a collapsed last line
    would produce)."""
    for extension_lines in (
        [("A2A-Extensions", _U), ("a2a-extensions", _P)],
        [("A2A-Extensions", f"{_U}, {_P}")],
    ):
        body = _live_group_published_call(extension_lines)
        assert body["error"]["details"], (
            f"the group operations answer the typed A2A body: {body}"
        )
        reason = body["error"]["details"][0]["reason"]
        assert reason in ("GROUP_NOT_PUBLISHED", "GROUP_EXECUTION_NOT_CONFIGURED"), (
            f"{reason}: {body}"
        )
        assert reason != "EXTENSION_SUPPORT_REQUIRED"


# ---------------------------------------------------------------------------
# Group publication story legs (T7): scripts/e2e-test/group_publication_story.py
# injects the LIVE outer-Gateway endpoints - the real shipped app listening
# on a loopback socket with the shipped route policy, a real ordinary BCS
# and the generic Fuse catalog behind it. The tests skip only when the
# story env is absent; the story harness asserts they RUN by parsing this
# output, so the new gates are never silently skipped where they matter.
# ---------------------------------------------------------------------------


def _story_env() -> tuple[str, str]:
    if "GROUP_PUBLICATION_STORY_GATEWAY" not in os.environ:
        pytest.skip("run via apps/bcs/scripts/e2e-test/group_publication_story.py")
    return (
        os.environ["GROUP_PUBLICATION_STORY_GATEWAY"].rstrip("/"),
        os.environ["GROUP_PUBLICATION_STORY_GROUP_ID"],
    )


def test_group_publication_story_gateway_serves_card_and_typed_refusals() -> None:
    """Anonymous card + all six operations through the story's REAL Gateway."""
    base, group_id = _story_env()
    card_path = f"/api/v1/collaboration/a2a/groups/{group_id}/agent-card.json"
    with httpx.Client(base_url=base, trust_env=False, timeout=10.0) as client:
        card = client.get(card_path, headers={"Accept": "application/json"})
        if card.status_code != 200:
            pytest.fail(
                f"the story Gateway must serve the published card: {card.status_code} {card.text}"
            )
        documented = card.json()["supportedInterfaces"][0]
        assert documented["url"] == f"{base}/api/v1/collaboration/a2a/groups/{group_id}"
        assert documented["protocolBinding"] == "HTTP+JSON"

        interface = documented["url"]
        caller_metadata = {_U: {"caller": {"id": "order-service", "name": "订单服务"}}}
        refused = client.post(
            f"{interface}/message:send",
            headers={"a2a-version": "1.0", "a2a-extensions": f"{_U}, {_P}"},
            json={
                "message": {
                    "messageId": "story-py-send",
                    "role": "ROLE_USER",
                    "parts": [{"text": "test"}],
                },
                "metadata": {**caller_metadata, "includeProgress": True},
            },
        )
        assert refused.status_code == 503, refused.text
        body = refused.json()
        reason = body["error"]["details"][0]["reason"]
        assert reason == "GROUP_EXECUTION_NOT_CONFIGURED", body
        assert refused.headers["content-type"].startswith("application/json"), (
            "a pre-stream refusal answers JSON, never an opened SSE"
        )

        listed = client.get(
            f"{interface}/tasks?pageSize=1",
            headers=[
                ("a2a-version", "1.0"),
                ("a2a-extensions", _U),
                ("bcs-group-caller-params", '{"caller":{"id":"order-service"}}'),
            ],
        )
        assert listed.status_code == 503, listed.text
        assert (
            listed.json()["error"]["details"][0]["reason"]
            == "GROUP_EXECUTION_NOT_CONFIGURED"
        )


def test_group_publication_story_gateway_refuses_duplicate_caller_params() -> None:
    """The duplicate caller-parameter header is refused at the story's REAL
    Gateway with the typed body - the wire log of a forwarded request."""
    base, group_id = _story_env()
    with httpx.Client(base_url=base, trust_env=False, timeout=10.0) as client:
        refused = client.post(
            f"/api/v1/collaboration/a2a/groups/{group_id}/message:send",
            headers=[
                ("a2a-version", "1.0"),
                ("a2a-extensions", _U),
                ("bcs-group-caller-params", _CALLER_PARAMS),
                ("BCS-Group-Caller-Params", '{"caller":{"id":"someone-else"}}'),
            ],
            json={
                "message": {
                    "messageId": "story-py-duplicate",
                    "parts": [{"text": "test"}],
                }
            },
        )
        assert refused.status_code == 400, refused.text
        body = refused.json()
        assert body["error"]["details"][0]["reason"] == "INVALID_CALL_PARAMETERS"
        assert body["error"]["details"][0]["domain"] == "bcs.avernet.com"
