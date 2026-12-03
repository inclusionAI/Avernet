"""The owner endpoint exercises actual BaaS routing with both engine legs mocked."""

import asyncio
import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from dependency_injector import providers
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from secbaas.community.adapters.web.routers.open_api import dependencies as auth
from secbaas.community.adapters.web.routers.open_api import message_router
from secbaas.community.api.bot_runtime import (
    BotBindingInfo,
    BotChatContext,
    WsConnectionInfo,
)
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.bootstrap import ApplicationContainer
from secbaas.community.bootstrap._chat_transport import build_pinned_chat_transport
from secbaas.community.core.service.bot_run import (
    BaasBotServiceConfig,
    BotBindingResolver,
)
from secbaas.community.core.service.bot_run import _async_chat_client_ws as ws_transport
from secbaas.community.core.service.bot_run import _owner_message as owner_message
from secbaas.community.core.service.bot_run._engine_adapter_registry import (
    BotEngineAdapterRegistry,
)
from secbaas.community.core.service.bot_run._owner_message import (
    DevicePinnedOwnerMessageService,
)
from secbaas.community.core.service.bot_run._ws_failure import WsFrame
from secbaas.community.core.service.bot_runtime.dispatcher import (
    DefaultBotWssDispatcher,
    _wss_dispatcher,
)
from secbaas.community.plugins.bot.engine_adapter.hermes.stub import MockHermesAdapter

from .test_message_router import _make_api_key_record, _make_eval_session_log

DEVICE = "DEVICE-expected"
BOT = "example-bot:owner"
TENANT = "tenant-a"
WS_PATH = "/api/openclaw/ws"
BASE_URL = "https://proxy.example.test/proxypass/provider-A:20003"
WS_URL = BASE_URL.replace("https:", "wss:") + WS_PATH
OWNER_PATH = "/openapi/v1/messages/owner"
ORDINARY_PATH = "/openapi/v1/messages"


def _request(*, session_id="agent:main:Existing-session"):
    metadata = {
        "bot_options": {"lifecycle_stage": "verify"},
        "sender_options": {"from": "owner"},
    }
    if session_id is not None:
        metadata["session_id"] = session_id
    return {
        "message": "synthetic owner message",
        "bot_id": BOT,
        "message_id": "request-123",
        "expected_device_id": DEVICE,
        "metadata": metadata,
    }


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setattr(_wss_dispatcher, "get_current_env", lambda: "pre")
    owner_binding = BotBindingInfo(
        bot_id="example-bot",
        entity_id="owner",
        device_provider="baas",
        device_id="bound-baas-bot",
        binding_id=123,
        bot_type="service",
    )
    resolver = MagicMock(resolve_binding=AsyncMock(return_value=owner_binding))
    bot = SimpleNamespace(id=12, bot_uuid="bound-baas-bot", tenant=TENANT, env="pre")
    bot_repo = MagicMock(get_active_by_bot_uuid=MagicMock(return_value=bot))
    expected = SimpleNamespace(
        device_uuid=DEVICE,
        provider_device_id="provider-A",
        tenant=TENANT,
        env="pre",
        status="ACTIVE",
    )
    other = SimpleNamespace(**vars(expected))
    other.device_uuid, other.provider_device_id = "DEVICE-other", "provider-B"
    device_repo = MagicMock(list_by_bot_id=MagicMock(return_value=[other, expected]))

    async def resolve_ws(*, paas_device_id, path, **_):
        assert paas_device_id == "provider-A"
        return WsConnectionInfo(
            ws_url=BASE_URL.replace("https:", "wss:") + path,
            target="provider-A:20003",
            token="fake-proxy-token",
            expires_at=datetime.now(UTC),
        )

    paas = MagicMock(resolve_ws_conn_info=AsyncMock(side_effect=resolve_ws))
    dispatcher = DefaultBotWssDispatcher(bot_repo, device_repo, paas)
    dispatcher.dispatch_bot_ws_conn_info = AsyncMock(
        wraps=dispatcher.dispatch_bot_ws_conn_info
    )
    monkeypatch.setattr(
        dispatcher,
        "_resolve_bot_device",
        AsyncMock(side_effect=AssertionError("affinity fallback")),
    )
    runs = MagicMock(get_by_run_id=MagicMock(return_value=None))
    adapter = MagicMock(
        ws_path=MagicMock(return_value=WS_PATH),
        session_consistency_key=MagicMock(return_value="agent:main:planned"),
        create_adapter_session=AsyncMock(return_value=("agent:main:created", False)),
    )
    session_client = MagicMock()
    session_client.return_value.__aenter__.return_value.get_session = AsyncMock(
        return_value=SimpleNamespace(id="agent:main:Existing-session")
    )
    monkeypatch.setattr(owner_message, "AsyncSessionClient", session_client)
    wire = MagicMock(
        connected=True,
        connect=AsyncMock(return_value={}),
        close=AsyncMock(),
        chat_send=AsyncMock(return_value={"ok": True, "payload": {"status": "ok"}}),
    )
    wire_factory = MagicMock(return_value=wire)
    monkeypatch.setattr(ws_transport, "BotWebSocketClient", wire_factory)
    hermes_adapter = MockHermesAdapter()
    service = DevicePinnedOwnerMessageService(
        binding_resolver=resolver,
        run_repository=runs,
        wss_dispatcher=dispatcher,
        adapters=BotEngineAdapterRegistry(
            {"openclaw": adapter, "hermes": hermes_adapter}
        ),
        config=BaasBotServiceConfig(adapter_port=20003),
        transport_factory=build_pinned_chat_transport,
        result_timeout=60,
    )
    record = _make_api_key_record()
    record.tenant = TENANT
    record.policy = json.dumps({"allowed_bots": ["example-bot:different-owner", BOT]})
    validator = MagicMock(verify=AsyncMock(return_value=record))
    ordinary = MagicMock(
        deliver_message=AsyncMock(return_value=("ordinary", "ordinary-sess"))
    )
    return SimpleNamespace(**locals())


@contextmanager
def _client(fx, *, old_server=False):
    app = FastAPI()
    container = ApplicationContainer()
    container.services.api_key_validator.override(providers.Object(fx.validator))
    container.services.owner_message_service.override(providers.Object(fx.service))
    container.services.bot_runner.override(providers.Object(fx.ordinary))
    container.services.eval_session_log.override(
        providers.Object(_make_eval_session_log())
    )
    container.wire(modules=[message_router, auth])
    # The old route set still has GET /messages/{message_id}, but no POST /messages/owner.
    router = APIRouter()
    router.routes = [
        route
        for route in message_router.router.routes
        if not old_server or route.path != OWNER_PATH
    ]
    app.include_router(router)
    try:
        with TestClient(app, headers={"Authorization": "Bearer mock-key"}) as client:
            yield client
    finally:
        container.unwire()


def _settle(client, service):
    async def settle():
        await asyncio.wait_for(asyncio.gather(*tuple(service._in_flight)), timeout=5)

    client.portal.call(settle)


def test_existing_session_sends_once_and_uses_exact_bot_tenant_stage_and_device(
    fixture,
):
    fx = fixture
    request = _request()
    with _client(fx) as client:
        result = client.post(OWNER_PATH, json=request)
        _settle(client, fx.service)
    assert result.status_code == 200, result.text
    assert result.json() == {
        "code": 0,
        "message": "success",
        "data": {
            "message_id": "request-123",
            "session_id": request["metadata"]["session_id"],
        },
    }
    assert (
        fx.resolver.resolve_binding.await_args_list
        == [call(bot_id=BOT, metadata={}, lifecycle_stage="verify")] * 2
    )
    assert (
        fx.bot_repo.get_active_by_bot_uuid.call_args_list
        == [call("bound-baas-bot", TENANT, "pre")] * 4
    )
    assert (
        fx.device_repo.list_by_bot_id.call_args_list
        == [call(bot_id=12, tenant=TENANT, env="pre")] * 4
    )
    assert (
        fx.dispatcher.dispatch_bot_ws_conn_info.await_args_list
        == [
            call(
                bot_uuid="bound-baas-bot",
                tenant=TENANT,
                port=20003,
                path=WS_PATH,
                device_uuid=DEVICE,
            )
        ]
        * 2
    )
    assert (
        fx.paas.resolve_ws_conn_info.await_args_list
        == [
            call(
                paas_device_id="provider-A", port=20003, path=WS_PATH, ws_conn_mode=None
            )
        ]
        * 2
    )
    fx.wire_factory.assert_called_once()
    assert fx.wire_factory.call_args.kwargs["uri"] == WS_URL
    assert fx.wire_factory.call_args.kwargs["follow_redirects"] is False
    fx.wire.chat_send.assert_awaited_once()
    args, kwargs = fx.wire.chat_send.await_args
    assert not args
    assert kwargs["session_key"] == request["metadata"]["session_id"]
    assert kwargs["message"] == request["message"]
    assert kwargs["auth_token"] == f"OPEN_API:app:{fx.record.api_key_prefix}"
    assert kwargs["app_id"] == fx.record.app_id
    assert kwargs["chat_metadata"]["sender_options"] == {"from": "owner"}
    fx.session_client.return_value.__aenter__.return_value.get_session.assert_awaited_once_with(
        request["metadata"]["session_id"], "openclaw"
    )
    fx.adapter.create_adapter_session.assert_not_awaited()
    fx.ordinary.deliver_message.assert_not_awaited()
    fx.runs.update_result.assert_called_once()


def test_registered_hermes_binding_is_rejected_before_device_lookup(fixture):
    fx = fixture
    fx.resolver.resolve_binding.return_value = replace(
        fx.owner_binding, engine_type="hermes"
    )
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request(session_id=None))
        _settle(client, fx.service)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["disposition"] == "not_sent"
    fx.resolver.resolve_binding.assert_awaited_once()
    assert fx.hermes_adapter.calls == []
    fx.dispatcher.dispatch_bot_ws_conn_info.assert_not_awaited()
    fx.bot_repo.get_active_by_bot_uuid.assert_not_called()
    fx.device_repo.list_by_bot_id.assert_not_called()
    fx.runs.insert_run.assert_not_called()
    fx.session_client.assert_not_called()
    fx.wire_factory.assert_not_called()
    fx.ordinary.deliver_message.assert_not_awaited()


def test_new_session_is_created_only_on_pinned_endpoint(fixture):
    fx = fixture
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request(session_id=None))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["session_id"] == "agent:main:created"
    fx.session_client.assert_called_once_with(
        base_url=BASE_URL,
        headers={"x-proxypass-token": "fake-proxy-token"},
        timeout=fx.service._config.request_timeout,
        follow_redirects=False,
    )
    assert fx.adapter.create_adapter_session.await_args.kwargs["user_id"] == "owner"
    assert fx.wire.chat_send.await_args.kwargs["session_key"] == "agent:main:created"
    assert fx.runs.update_session_id.call_args == call(
        "request-123", "agent:main:created"
    )


@pytest.mark.parametrize(
    "failure",
    [
        "missing",
        "wrong-case",
        "wrong-tenant",
        "wrong-env",
        "inactive",
        "ambiguous",
        "no-provider",
        "shared-provider",
        "shared-provider-with-template",
    ],
)
def test_no_send_even_with_alternate_active_device(fixture, failure):
    fx = fixture
    if failure == "missing":
        fx.device_repo.list_by_bot_id.return_value = [fx.other]
    elif failure == "wrong-case":
        fx.expected.device_uuid = DEVICE.lower()
    elif failure == "wrong-tenant":
        fx.expected.tenant = "tenant-b"
    elif failure == "wrong-env":
        fx.expected.env = "prod"
    elif failure == "inactive":
        fx.expected.status = "PENDING"
    elif failure == "ambiguous":
        fx.device_repo.list_by_bot_id.return_value.append(fx.expected)
    elif failure == "no-provider":
        fx.expected.provider_device_id = ""
    elif failure == "shared-provider":
        fx.other.provider_device_id = fx.expected.provider_device_id
    elif failure == "shared-provider-with-template":
        fx.other.provider_device_id = f"{fx.expected.provider_device_id}@42"
    with _client(fx) as client:
        assert client.post(OWNER_PATH, json=_request()).status_code in (409, 502)
    fx.wire_factory.assert_not_called()
    fx.paas.resolve_ws_conn_info.assert_not_awaited()
    fx.runs.insert_run.assert_not_called()
    fx.ordinary.deliver_message.assert_not_awaited()


@pytest.mark.parametrize("change", ["binding", "membership", "endpoint", "uuid"])
def test_final_recheck_blocks_route_drift_after_connection(fixture, change):
    fx = fixture

    async def connect():
        if change == "binding":
            fx.resolver.resolve_binding.return_value = replace(
                fx.owner_binding, binding_id=456
            )
        elif change == "membership":
            fx.device_repo.list_by_bot_id.return_value = [fx.other]
        elif change == "endpoint":
            fx.paas.resolve_ws_conn_info.side_effect = None
            fx.paas.resolve_ws_conn_info.return_value = WsConnectionInfo(
                ws_url=WS_URL.replace("provider-A", "changed"),
                target="changed:20003",
                token="fake-token",
                expires_at=datetime.now(UTC),
            )
        elif change == "uuid":
            fx.dispatcher.dispatch_bot_ws_conn_info.side_effect = [
                WsConnectionInfo(
                    ws_url=WS_URL,
                    target="provider-A:20003",
                    token="fake-token",
                    expires_at=datetime.now(UTC),
                    device_id="provider-A",
                    device_uuid="",
                )
            ]
        return {}

    fx.wire.connect.side_effect = connect
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request(session_id=None))
        _settle(client, fx.service)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["disposition"] == "not_sent"
    fx.adapter.create_adapter_session.assert_awaited_once()
    fx.wire.chat_send.assert_not_awaited()
    fx.wire.close.assert_awaited_once()
    fx.runs.update_error.assert_called_once()
    fx.runs.update_result.assert_not_called()


@pytest.mark.parametrize("ack", [None, {}, {"ok": False}, {"ok": "true"}])
def test_missing_or_negative_ack_never_becomes_success_and_is_not_replayed(
    fixture, ack
):
    fx = fixture
    if ack is None:
        fx.wire.chat_send.side_effect = TimeoutError
    else:
        fx.wire.chat_send.return_value = ack
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request())
    assert response.status_code == (504 if ack is None else 502)
    assert response.json()["detail"]["disposition"] == "unconfirmed"
    fx.wire.chat_send.assert_awaited_once()
    fx.runs.update_result.assert_not_called()
    fx.ordinary.deliver_message.assert_not_awaited()


def test_untrusted_caller_and_duplicate_ids_do_not_send(fixture):
    fx = fixture
    with _client(fx) as client:
        fx.validator.verify.return_value = None
        assert client.post(OWNER_PATH, json=_request()).status_code == 401
        fx.validator.verify.return_value = fx.record
        fx.record.app_type = "bot"
        assert client.post(OWNER_PATH, json=_request()).status_code == 403
        fx.record.app_type = "app"
        fx.record.policy = json.dumps({"allowed_bots": ["example-bot:another-owner"]})
        assert client.post(OWNER_PATH, json=_request()).status_code == 403
        fx.record.policy = json.dumps({"allowed_bots": [BOT]})
        fx.runs.get_by_run_id.return_value = object()
        assert client.post(OWNER_PATH, json=_request()).status_code == 409
    fx.wire_factory.assert_not_called()
    fx.resolver.resolve_binding.assert_not_awaited()


def test_malformed_pins_modes_or_overrides_are_rejected(fixture):
    fx = fixture
    with _client(fx) as client:
        for patch in (
            {"bot_id": "example-bot"},
            {"bot_id": "example-bot:"},
            {"bot_id": "example-bot:owner:other"},
            {"expected_device_id": None},
            {"expected_device_id": ""},
            {"expected_device_id": "   "},
            {"bot_id": "example-bot:"},
            {"bot_id": "example-bot:owner:other"},
            {"metadata": {"tenant": "other-tenant"}},
            {"metadata": {"session_id": " "}},
            {"metadata": {"bot_options": {"lifecycle_stage": "all"}}},
            {"metadata": {"sender_options": {"from": "other"}}},
            {"metadata": {"caller_token": "fake", "user_id": "other"}},
        ):
            assert (
                client.post(OWNER_PATH, json={**_request(), **patch}).status_code == 422
            )
        body = _request()
        del body["expected_device_id"]
        assert client.post(OWNER_PATH, json=body).status_code == 422
    fx.wire_factory.assert_not_called()


def test_distinct_route_fails_closed_on_old_server_and_preserves_ordinary_contract(
    fixture,
):
    fx = fixture
    with _client(fx, old_server=True) as client:
        assert client.head(OWNER_PATH).status_code in (404, 405)
        assert client.post(OWNER_PATH, json=_request()).status_code in (404, 405)
        fx.ordinary.deliver_message.assert_not_awaited()
        ordinary = client.post(
            ORDINARY_PATH, json={"bot_id": BOT, "message": "ordinary"}
        )
        assert ordinary.status_code == 200
        assert ordinary.json()["data"] == {
            "message_id": "ordinary",
            "session_id": "ordinary-sess",
        }
        assert (
            fx.ordinary.deliver_message.await_args.kwargs["bot_id"]
            == "example-bot:different-owner"
        )
    fx.wire_factory.assert_not_called()


def test_missing_or_rewritten_explicit_session_never_creates_or_sends(fixture):
    fx = fixture
    session = fx.session_client.return_value.__aenter__.return_value
    session.get_session.side_effect = [
        SimpleNamespace(id="another-session"),
        RuntimeError("not found"),
    ]
    with _client(fx) as client:
        for status_code in (409, 502):
            response = client.post(OWNER_PATH, json=_request())
            assert response.status_code == status_code, response.text
            assert response.json()["detail"]["disposition"] == "not_sent"
    fx.adapter.create_adapter_session.assert_not_awaited()
    fx.wire_factory.assert_not_called()


async def test_ack_returns_without_closing_the_pinned_connection(fixture):
    fx = fixture
    session_id = "agent:main:Existing-session"

    async def accept(**kwargs):
        ack = WsFrame(
            {"ok": True, "payload": {"status": "started", "runId": "actual"}}, object()
        )
        fx.wire.on_chat_send_ack.call_args.args[0](kwargs["session_key"], ack)
        return ack

    fx.wire.chat_send.side_effect = accept
    received = await fx.service.deliver(
        bot_id=BOT,
        expected_device_id=DEVICE,
        lifecycle_stage="verify",
        message_id="run-pinned",
        session_id=session_id,
        message="synthetic",
        context=BotChatContext(
            api_key_prefix="mock-key", app_id="fixture", app_type="app", tenant=TENANT
        ),
    )
    assert received == ("run-pinned", session_id)
    fx.wire.chat_send.assert_awaited_once()
    fx.wire.close.assert_not_awaited()
    fx.runs.update_result.assert_not_called()
    tasks = tuple(fx.service._in_flight)
    assert len(tasks) == 1
    on_chat = next(
        args[1] for args, _ in fx.wire.on_event.call_args_list if args[0] == "chat"
    )
    wrong = {"sessionKey": session_id, "state": "final", "runId": "another"}
    on_chat(wrong)
    await asyncio.sleep(0)
    fx.wire.close.assert_not_awaited()
    fx.runs.update_result.assert_not_called()
    on_chat({**wrong, "runId": "actual"})
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)
    fx.wire.close.assert_awaited_once()
    fx.runs.update_result.assert_called_once()


async def test_ack_without_run_id_cannot_close_on_uncorrelated_terminal(fixture):
    fx = fixture
    fx.service._result_timeout = 0.1
    session_id = "agent:main:Existing-session"

    async def accept(**kwargs):
        ack = WsFrame({"ok": True, "payload": {"accepted": True}}, object())
        fx.wire.on_chat_send_ack.call_args.args[0](kwargs["session_key"], ack)
        return ack

    fx.wire.chat_send.side_effect = accept
    assert await fx.service.deliver(
        bot_id=BOT,
        expected_device_id=DEVICE,
        lifecycle_stage="verify",
        message_id="run-without-id",
        session_id=session_id,
        message="synthetic",
        context=BotChatContext(
            api_key_prefix="mock-key", app_id="fixture", app_type="app", tenant=TENANT
        ),
    ) == ("run-without-id", session_id)
    tasks = tuple(fx.service._in_flight)
    on_chat = next(
        args[1] for args, _ in fx.wire.on_event.call_args_list if args[0] == "chat"
    )
    on_chat({"sessionKey": session_id, "state": "final", "runId": "another"})
    on_chat({"sessionKey": session_id, "state": "final"})
    await asyncio.sleep(0)
    fx.wire.close.assert_not_awaited()
    await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
    fx.wire.close.assert_awaited_once()
    fx.runs.update_error.assert_called_once()
    fx.runs.update_result.assert_not_called()


async def test_cancel_before_final_pin_check_cannot_send_later(fixture):
    fx = fixture
    verifying = asyncio.Event()
    allow_verification = asyncio.Event()

    async def binding(**_):
        if fx.resolver.resolve_binding.await_count == 2:
            verifying.set()
            await allow_verification.wait()
        return fx.owner_binding

    fx.resolver.resolve_binding.side_effect = binding
    delivery = asyncio.create_task(
        fx.service.deliver(
            bot_id=BOT,
            expected_device_id=DEVICE,
            lifecycle_stage="verify",
            message_id="run-cancelled",
            session_id="agent:main:Existing-session",
            message="synthetic",
            context=BotChatContext(
                api_key_prefix="mock-key",
                app_id="fixture",
                app_type="app",
                tenant=TENANT,
            ),
        )
    )
    await asyncio.wait_for(verifying.wait(), timeout=5)
    tasks = tuple(fx.service._in_flight)
    delivery.cancel()
    with pytest.raises(asyncio.CancelledError):
        await delivery
    allow_verification.set()
    await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=5)
    fx.wire.chat_send.assert_not_awaited()
    fx.wire.close.assert_awaited_once()
    fx.runs.update_error.assert_called_once()


def test_capability_probe_checks_auth_but_never_resolves_or_sends(fixture):
    fx = fixture
    with _client(fx, old_server=True) as client:
        assert client.head(OWNER_PATH).status_code in (404, 405)
    with _client(fx) as client:
        response = client.head(OWNER_PATH)
        assert response.status_code == 204
        assert response.headers["Cache-Control"] == "no-store"
        assert response.content == b""
        fx.record.tenant = ""
        assert client.head(OWNER_PATH).status_code == 403
        fx.validator.verify.return_value = None
        assert client.head(OWNER_PATH).status_code == 401
    fx.resolver.resolve_binding.assert_not_awaited()
    fx.runs.insert_run.assert_not_called()
    fx.session_client.assert_not_called()
    fx.wire_factory.assert_not_called()
    fx.ordinary.deliver_message.assert_not_awaited()


@pytest.mark.parametrize("app_type", ["app", "system"])
def test_owner_head_is_authenticated_bodyless_and_target_independent(fixture, app_type):
    fx = fixture
    fx.record.app_type = app_type
    fx.record.policy = None  # No target permission is checked or granted by HEAD.
    with _client(fx) as client:
        response = client.head(OWNER_PATH, params={"bot_id": "unavailable"})
        assert response.status_code == 204
        assert response.content == b""
        assert response.headers["cache-control"] == "no-store"
        assert client.post(OWNER_PATH, json=_request()).status_code == 403
    fx.resolver.resolve_binding.assert_not_awaited()
    fx.runs.insert_run.assert_not_called()
    fx.wire_factory.assert_not_called()
    fx.ordinary.deliver_message.assert_not_awaited()


def test_owner_head_rejects_missing_malformed_invalid_and_unscoped_keys(fixture):
    fx = fixture
    with _client(fx) as client:
        auth_header = client.headers.pop("authorization")
        assert client.head(OWNER_PATH).status_code == 401
        assert (
            client.head(
                OWNER_PATH, headers={"Authorization": "Basic invalid"}
            ).status_code
            == 400
        )
        client.headers["Authorization"] = auth_header
        fx.validator.verify.return_value = None
        assert client.head(OWNER_PATH).status_code == 401
        fx.validator.verify.return_value = fx.record
        fx.record.app_type = "bot"
        assert client.head(OWNER_PATH).status_code == 403
        fx.record.app_type = "app"
        fx.record.tenant = ""
        assert client.head(OWNER_PATH).status_code == 403
        assert client.post(OWNER_PATH, json=_request()).status_code == 403
    fx.resolver.resolve_binding.assert_not_awaited()
    fx.wire_factory.assert_not_called()


@pytest.mark.parametrize(
    "stage, expected",
    [("online", 200), ("verify", 409), ("draft", 409), ("personal", 422)],
)
def test_personal_bot_can_use_only_online(fixture, stage, expected):
    fx = fixture
    fx.resolver.resolve_binding.return_value = replace(
        fx.owner_binding, bot_type="personal"
    )
    request = _request()
    request["metadata"]["bot_options"]["lifecycle_stage"] = stage
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=request)
    assert response.status_code == expected, response.text
    if expected == 200:
        assert [
            kwargs["lifecycle_stage"]
            for _, kwargs in fx.resolver.resolve_binding.await_args_list
        ] == ["online", "online"]
        fx.wire.chat_send.assert_awaited_once()
    else:
        fx.paas.resolve_ws_conn_info.assert_not_awaited()
        fx.wire_factory.assert_not_called()
        if expected == 409:
            assert response.json()["detail"]["disposition"] == "not_sent"


@pytest.mark.parametrize(
    "url, token",
    [
        ("ws://localhost:20003" + WS_PATH, ""),
        (WS_URL.replace("wss:", "ws:"), "fake-proxy-token"),
        (WS_URL.replace("provider-A", "provider-B"), "fake-proxy-token"),
        (WS_URL, ""),
    ],
)
def test_only_target_addressed_tls_proxy_routes_can_send(fixture, url, token):
    fx = fixture
    fx.paas.resolve_ws_conn_info.side_effect = None
    fx.paas.resolve_ws_conn_info.return_value = WsConnectionInfo(
        ws_url=url, target="provider-A:20003", token=token, expires_at=datetime.now(UTC)
    )
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request())
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["disposition"] == "not_sent"
    fx.session_client.assert_not_called()
    fx.wire_factory.assert_not_called()


@pytest.mark.parametrize("point", ["before_send", "during_send"])
def test_deadline_reports_disposition_without_replaying(fixture, point):
    fx = fixture
    fx.service._config = fx.service._config.model_copy(update={"request_timeout": 0.25})

    async def stall():
        await asyncio.Event().wait()

    if point == "before_send":
        fx.wire.connect.side_effect = stall
    else:

        async def stall_send(**_):
            await stall()

        fx.wire.chat_send.side_effect = stall_send

    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request())
    assert response.status_code == 504, response.text
    sent = point == "during_send"
    assert response.json()["detail"]["disposition"] == (
        "unconfirmed" if sent else "not_sent"
    )
    assert fx.wire.chat_send.await_count == int(sent)
    fx.ordinary.deliver_message.assert_not_awaited()


def test_membership_lost_during_final_endpoint_resolution(fixture):
    fx = fixture
    resolve = fx.paas.resolve_ws_conn_info.side_effect

    async def detach(**kwargs):
        if fx.paas.resolve_ws_conn_info.await_count == 2:
            fx.device_repo.list_by_bot_id.return_value = [fx.other]
        return await resolve(**kwargs)

    fx.paas.resolve_ws_conn_info.side_effect = detach
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request())
        _settle(client, fx.service)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["disposition"] == "not_sent"
    fx.wire.chat_send.assert_not_awaited()
    fx.wire.close.assert_awaited_once()


def test_exact_owner_policy_does_not_alias_opaque_owner_ids(fixture):
    fx = fixture
    fx.record.policy = json.dumps({"allowed_bots": ["example-bot:0owner"]})
    with _client(fx) as client:
        assert client.post(OWNER_PATH, json=_request()).status_code == 403
    fx.resolver.resolve_binding.assert_not_awaited()
    fx.wire_factory.assert_not_called()


def test_missing_verified_binding_does_not_try_online_or_draft(fixture):
    fx = fixture
    provider = MagicMock(
        get_binding=AsyncMock(side_effect=PaasError(ErrorCode.NOT_FOUND, "no binding"))
    )
    fx.service._binding_resolver = BotBindingResolver(provider)
    with _client(fx) as client:
        response = client.post(OWNER_PATH, json=_request())
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["disposition"] == "not_sent"
    provider.get_binding.assert_awaited_once_with(
        bot_id="example-bot", owner_id="owner", stage="verify", default_tag=None
    )
    fx.bot_repo.get_active_by_bot_uuid.assert_not_called()
    fx.session_client.assert_not_called()
    fx.wire_factory.assert_not_called()
