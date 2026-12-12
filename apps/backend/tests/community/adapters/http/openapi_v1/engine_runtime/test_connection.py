"""Endpoint tests for the connection endpoint (Track C, Task 10)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, Module

from tests.community.adapters.http.openapi_v1.conftest import (
    user_scoped_client,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.engine_runtime.connection import (
    router,
)
from agentclaw.community.api.engine_connection_service import (
    EngineConnectionServiceProtocol,
)
from agentclaw.community.api.engine_runtime_service import EngineRuntimeRelayProtocol
from agentclaw.community.api.expert_chat_service import ExpertChatServiceProtocol
from agentclaw.community.api.human_bot_friendship_service import (
    HumanBotFriendshipServiceProtocol,
)
from agentclaw.community.core.engine_runtime.errors import EngineDeviceNotReadyError
from agentclaw.community.core.engine_runtime.models import (
    ConnectionResult,
    EngineResult,
    SocketInfo,
)
from agentclaw.community.di.config import GatewayEndpoint

from .conftest import BOT, OWNER, fails, ok

URL = f"/openapi/v1/bots/{BOT}/connection"


class FakeConnections:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.raises: Exception | None = None
        # Optional second socket, mirroring the core service's additive a2a
        # behavior: set by tests that exercise the published shape.
        self.extra_socket: SocketInfo | None = None
        # User-gray refusal mirroring the core service's negative result.
        self.a2a_withheld: bool = False

    def __set_relay(self, relay):  # wired by the fixture
        self._relay = relay

    def build(
        self, *, bot_id, owner_id, caller_id, stage, device_uuid=None, session_id=None
    ) -> ConnectionResult:
        # The real service resolves the addressed bot and adjudicates the
        # caller before touching the device service; model that, or a foreign
        # bot / non-operator appears to succeed here.
        self._relay.resolve_bot(bot_id, owner_id, caller_id)
        self.calls.append(
            {
                "bot_id": bot_id,
                "owner_id": owner_id,
                "caller_id": caller_id,
                "stage": stage,
                **({"device_uuid": device_uuid} if device_uuid is not None else {}),
                **({"session_id": session_id} if session_id is not None else {}),
            }
        )
        if self.raises is not None:
            raise self.raises
        sockets = [
            SocketInfo(
                kind="chat",
                url=(
                    "wss://gw.example/openapi/v1/bots/messages/ws/tgt/api/openclaw/ws"
                    "?x-proxypass-token=tok"
                ),
            )
        ]
        if self.extra_socket is not None:
            sockets.append(self.extra_socket)
        return ConnectionResult(
            engine="openclaw",
            expires_at="2026-07-30T14:30:00+00:00",
            sockets=sockets,
            a2a_withheld=self.a2a_withheld,
        )


@pytest.fixture
def connections(relay):
    fake = FakeConnections()
    fake._FakeConnections__set_relay(relay)
    return fake


@pytest.fixture
def client(relay, connections, friendships, expert):
    class _M(Module):
        def configure(self, binder):
            binder.bind(EngineRuntimeRelayProtocol, to=relay)
            binder.bind(EngineConnectionServiceProtocol, to=connections)
            binder.bind(HumanBotFriendshipServiceProtocol, to=friendships)
            binder.bind(ExpertChatServiceProtocol, to=expert)
            binder.bind(
                GatewayEndpoint,
                to=GatewayEndpoint(base_url="https://gw.example"),
            )

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": OWNER}
    attach_injector(app, Injector([_M()]))
    return user_scoped_client(app, OWNER)


def _caps(*supported: str) -> EngineResult:
    return EngineResult(data={"supported": list(supported)})


def test_chat_socket_is_offered(client, relay):
    data = ok(client.get(URL))
    assert [s["kind"] for s in data["sockets"]] == ["chat"]
    assert data["sockets"][0]["url"].startswith("wss://")
    assert data["engine"] == "openclaw"
    assert data["expires_at"]


def test_connection_pins_requested_instance(client, relay, connections):
    relay.set_bot_type("service")
    ok(client.get(URL, params={"stage": "online", "device_uuid": "device-B"}))
    assert connections.calls[-1]["device_uuid"] == "device-B"
    assert connections.calls[-1]["stage"] == "online"


def test_connection_passes_session_id_as_lossless_traffic_key(
    client, relay, connections
):
    """The openapi connection entry is the production chat entry; the session
    identity is what the staged rollout buckets on, so it must reach the
    resolver verbatim rather than being dropped at the adapter."""
    relay.set_bot_type("service")
    ok(client.get(URL, params={"stage": "online", "session_id": "conv-1"}))
    assert connections.calls[-1]["session_id"] == "conv-1"


def test_no_terminal_socket_is_offered(client, relay):
    """Removed deliberately — the spec excludes an interactive shell on a
    tenant's device from v1 at any scope."""
    assert [s["kind"] for s in ok(client.get(URL))["sockets"]] == ["chat"]


def test_an_a2a_socket_is_served_verbatim(client, relay, connections):
    """When the core service hands the endpoint an A2A base, the published
    JSON carries it as issued — the URL untouched, no extra field beside
    kind/url. The kind is a real enum value, so the response validates."""
    connections.extra_socket = SocketInfo(
        kind="a2a", url="http://bot-a1b2-vc.stable.alipay.net:32196"
    )
    socket = ok(client.get(URL))["sockets"][1]
    assert socket == {
        "kind": "a2a",
        "url": "http://bot-a1b2-vc.stable.alipay.net:32196",
    }


def test_no_capability_probe_is_needed(client, relay):
    """Chat is derived from the bot's active engine, a backend fact. Dropping
    the terminal socket also dropped a device call from this endpoint."""
    ok(client.get(URL))
    assert relay.calls == []


def test_a2a_http_headers_survive_response_validation_without_changing_ws(client, connections):
    connections.extra_socket = SocketInfo(
        kind="a2a", url="https://proxy.example/proxypass/ARCA_test:20003",
        headers={"X-PROXYPASS-TOKEN": "proxy-token"},
    )
    data = ok(client.get(URL))
    assert set(data["sockets"][0]) == {"kind", "url"}
    assert data["sockets"][1]["headers"] == {"X-PROXYPASS-TOKEN": "proxy-token"}


def test_payload_never_exposes_routing_internals(client, relay):
    """No target, type, or bare token field — that hand-off is what this
    endpoint exists to replace. ``a2a_withheld`` is the allowed governance
    exception: it carries no address material, it *orders the caller not to
    derive or reuse one* (user-level gray release)."""
    data = ok(client.get(URL))
    assert set(data) == {"engine", "expires_at", "sockets", "a2a_withheld"}
    for socket in data["sockets"]:
        # ``url`` is the only field. The credential rides inside it — a browser
        # can carry one nowhere else on a handshake — and a second copy in a
        # ``headers`` field would leave a caller guessing which one is honoured.
        assert set(socket) == {"kind", "url"}
        assert "target" not in socket and "type" not in socket
        assert "token" not in socket


def test_withheld_reaches_http_json_as_true(client, connections):
    """The refusal must survive core → HTTP assembly: the router composes
    ``Connection`` by hand, and a missing copy would silently fall back to the
    schema default ``False`` — turning an explicit gray refusal back into
    "no address available" and letting derivable direct topologies probe
    their way around the gate (review round-2 P1)."""
    connections.a2a_withheld = True
    data = ok(client.get(URL))
    assert data["a2a_withheld"] is True


def test_withheld_defaults_false_when_core_says_nothing(client):
    data = ok(client.get(URL))
    assert data["a2a_withheld"] is False


def test_connection_build_failure_is_enveloped(client, relay, connections):
    connections.raises = EngineDeviceNotReadyError("no binding")
    fails(client.get(URL), 409)


def test_foreign_bot_is_masked_404_without_building_a_connection(
    client, relay, connections
):
    assert fails(client.get("/openapi/v1/bots/other/connection"), 404)
    assert relay.calls == []
    assert connections.calls == []


def test_the_service_is_called_with_the_verified_caller_and_named_owner(
    client, connections
):
    """The caller comes from the principal, never the request body; the owner
    defaults to the caller; the stage defaults to the draft — so a request
    naming nothing behaves exactly as before the expansion."""
    ok(client.get(URL))
    assert connections.calls[0] == {
        "bot_id": BOT,
        "owner_id": OWNER,
        "caller_id": OWNER,
        "stage": "draft",
    }


def test_explicit_friend_connection_is_session_scoped(
    client, connections, friendships, expert
):
    friendships.allowed = True

    data = ok(
        client.get(
            URL,
            params={"f_user_id": "friend-1", "session_id": "friend-session"},
        )
    )

    assert data == {
        "engine": "openclaw",
        "expires_at": "2026-09-07T08:09:09+00:00",
        "a2a_withheld": False,
        "sockets": [
            {
                "kind": "chat",
                "url": (
                    "wss://gw.example/openapi/v1/bots/messages/ws/"
                    "ARCA_SANDBOX-test@0:20003/api/openclaw/ws"
                    "?x-proxypass-token="
                    "header.eyJleHAiOjE3ODg3Njg1NDl9.signature"
                ),
            }
        ],
    }
    serialized = str(data)
    assert "internal.invalid" not in serialized
    assert "bind_id" not in serialized
    assert connections.calls == []
    connect = next(call for call in expert.calls if call[0] == "connect_chat_session")
    assert connect[2]["user_id"] == "friend-1"
    assert connect[2]["bcn_friend_authorized"] is True


def test_explicit_friend_connection_requires_session_id(client, friendships, expert):
    friendships.allowed = True
    response = client.get(URL, params={"f_user_id": "friend-1"})
    assert fails(response, 404)["message"] == "Not found"
    assert expert.calls == []


def test_owner_caller_connection_uses_the_subject_instance(
    client, relay, connections, friendships, expert
):
    relay.set_bot_type("service")
    relay.set_call_type("caller")

    data = ok(client.get(URL, params={
        "owner_id": OWNER, "f_user_id": OWNER,
        "session_id": "caller-session", "stage": "online",
    }))

    assert data["engine"] == "openclaw"
    assert connections.calls == []
    assert friendships.calls == []
    connect = next(call for call in expert.calls if call[0] == "connect_chat_session")
    assert connect[2]["user_id"] == OWNER


def test_friend_connection_preserves_not_ready_polling_contract(
    client, friendships, expert
):
    friendships.allowed = True
    expert.connection_result = {"connection": None, "need_poll": True}

    data = ok(
        client.get(
            URL,
            params={"f_user_id": "friend-1", "session_id": "friend-session"},
        )
    )

    assert data == {
        "session_id": "friend-session",
        "need_poll": True,
        "connection": None,
    }


def test_friend_connection_keeps_the_existing_poll_response(
    client, friendships, expert
):
    friendships.allowed = True
    expert.connection_result = {"connection": None, "need_poll": True}

    data = ok(
        client.get(
            URL,
            params={"f_user_id": "friend-1", "session_id": "friend-session"},
        )
    )

    assert data == {
        "session_id": "friend-session",
        "need_poll": True,
        "connection": None,
    }


@pytest.mark.parametrize(
    "connection",
    [
        None,
        {"engine_type": "openclaw", "token": "header.payload.signature"},
        {"engine_type": "openclaw", "target": "target"},
        {"engine_type": "openclaw", "target": "target", "token": "opaque"},
    ],
)
def test_ready_friend_connection_refuses_incomplete_upstream_material(
    client, friendships, expert, connection
):
    friendships.allowed = True
    expert.connection_result = {"connection": connection}

    response = client.get(
        URL,
        params={"f_user_id": "friend-1", "session_id": "friend-session"},
    )

    assert fails(response, 502)["message"] == "Engine service error"


def test_friend_connection_rejects_instance_selection(client, connections):
    response = client.get(URL, params={"f_user_id": "friend", "session_id": "s1", "device_uuid": "device-a"})
    assert response.status_code == 404
    assert connections.calls == []


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (404, {"detail": {"error": "NO_ACTIVE_DEVICES"}}, 409),
        (503, {"detail": {"error": "NO_ACTIVE_DEVICES"}}, 409),
        (404, {"detail": {"error": "BOT_NOT_FOUND"}}, 502),
        (404, "NO_ACTIVE_DEVICES", 502),
        (503, {"detail": {"error": "OTHER"}}, 502),
        (500, {"detail": {"error": "NO_ACTIVE_DEVICES"}}, 502),
        (None, None, 502),
    ],
)
def test_baas_http_failure_through_device_router_and_public_api(
    status, body, expected, friendships, expert
):
    """Exercise parsing, provider wrapping, router, core mapping and HTTP envelope."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    import httpx

    from agentclaw.community.core.bot_collaborator.models import PermissionLevel
    from agentclaw.community.core.devices.services.baas_device_service import BaasDeviceService
    from agentclaw.community.core.devices.services.device_service_router import DeviceServiceRouter
    from agentclaw.community.core.engine_runtime.connection import EngineConnectionService
    from agentclaw.community.core.service_bot.services.baas_service import BaasService

    repo = Mock()
    repo.get_by_id.return_value = SimpleNamespace(
        device_id="BOT-test", device_provider="baas", status="ACTIVE"
    )
    repo.get_active_by_bot_and_owner.return_value = SimpleNamespace(id=42)
    request = httpx.Request("GET", "https://baas.example/ws-info")
    http = Mock()
    if status is None:
        http.get.side_effect = httpx.ReadTimeout("timeout", request=request)
    elif isinstance(body, str):
        http.get.return_value = httpx.Response(status, text=body, request=request)
    else:
        http.get.return_value = httpx.Response(status, json=body, request=request)
    baas = BaasService(
        baas_api_base="https://baas.example", tenant="test", template_uuid="test",
        bot_repo=Mock(), bot_publish_repo=Mock(), system_config_service=Mock(),
        storage_path=Mock(), device_binding_repo=repo, default_ttl_minutes=60,
        sandbox_registry=Mock(), http_client=http, general_http_client=Mock(),
        secret_resolver=Mock(), common_whitelist_service=Mock(),
        outbound_rule_provider=Mock(), startup_script_reader=Mock(), deploy_composer=Mock(),
    )
    bot_query = Mock()
    device = BaasDeviceService(
        repository=repo, baas_service=baas, bot_query=bot_query, bot_sync=Mock(),
        oss_record_repo=Mock(), mcp_sync=Mock(), template_resolver=Mock(),
        layout_confirmation=Mock(),
    )
    router_service = DeviceServiceRouter(
        repository=repo, bot_query=bot_query, providers={"baas": device},
        default_provider_key="baas",
    )
    bots = Mock()
    bots.get_bot_by_address.return_value = {
        "id": 1, "bot_id": BOT, "owner_id": OWNER, "bot_type": "personal",
        "active_engine": "openclaw", "public": "0",
    }
    collaborators = Mock()
    collaborators.get_operable_permission_level.return_value = PermissionLevel.OWNER
    connection_service = EngineConnectionService(
        bots, repo, router_service, GatewayEndpoint(base_url="https://gw.example"),
        collaborators, Mock(), desktop_connections=Mock(),
    )

    class _M(Module):
        def configure(self, binder):
            binder.bind(EngineConnectionServiceProtocol, to=connection_service)
            # The public router also owns subject-scoped Caller routing;
            # this case omits f_user_id, so the relay is bound only to
            # satisfy the complete production dependency graph.
            binder.bind(EngineRuntimeRelayProtocol, to=Mock())
            binder.bind(HumanBotFriendshipServiceProtocol, to=friendships)
            binder.bind(ExpertChatServiceProtocol, to=expert)
            binder.bind(GatewayEndpoint, to=GatewayEndpoint(base_url="https://gw.example"))

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": OWNER}
    attach_injector(app, Injector([_M()]))
    response = user_scoped_client(app, OWNER).get(URL)
    assert response.status_code == expected
    assert "NO_ACTIVE_DEVICES" not in response.text
    assert "baas.example" not in response.text
