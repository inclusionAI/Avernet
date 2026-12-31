"""Authorization regression tests for cloud device connection and instance queries.

Covers both service-layer enforcement and HTTP router integration for:
- GET /api/v1/devices/{binding_id}/connection
- GET /api/v1/devices/bots/{bot_id}/connection
- GET /api/v1/devices/{binding_id}/instances
- GET /api/v1/devices/bots/{bot_id}/instances
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.auth.dependencies import (
    get_current_user,
    get_device_connection_user,
)
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.adapters.http.devices.router import router as devices_router
from agentclaw.community.api.device_service import DeviceServiceProtocol
from agentclaw.community.core.access import admin_scopes
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.devices.errors import (
    DeviceNotFoundError,
    InvalidDeviceStatusError,
)
from agentclaw.community.core.devices.models import OperatorContext
from agentclaw.community.core.devices.repository.record import DeviceBindingRecord
from agentclaw.community.core.devices.services import device_instance_service as dis_mod
from agentclaw.community.core.devices.services.baas_device_service import BaasDeviceService
from agentclaw.community.core.devices.services.baas_template_resolver import (
    BaasTemplateResolution,
)
from agentclaw.community.core.devices.services.device_service import BAAS_DEVICE_PROVIDER
from agentclaw.community.core.devices.services.device_service_router import (
    DeviceServiceRouter,
)
from agentclaw.community.core.service_bot.repository.models import BotPublishRecord
from agentclaw.community.core.service_bot.services.deploy.provider_resolver import (
    TECLAW_DEVICE_PROVIDER,
)


def _operator(staff_id: str) -> OperatorContext:
    return OperatorContext(
        staff_id=staff_id,
        staff=staff_id,
        nick_name=staff_id,
        operator_name=staff_id,
        tenant_id="default",
    )


def _binding(
    *,
    binding_id: int = 1001,
    entity_id: str = "owner-1",
    device_provider: str = BAAS_DEVICE_PROVIDER,
    status: str = "ACTIVE",
    env: str = "dev",
    device_props: dict | None = None,
) -> DeviceBindingRecord:
    return DeviceBindingRecord(
        id=binding_id,
        entity_id=entity_id,
        entity_type="staff",
        device_id="BOT-uuid-001",
        device_provider=device_provider,
        env=env,
        device_props=device_props if device_props is not None else {"bolt_id": "bot-1"},
        status=status,
        apply_reason=None,
        applied_by=entity_id,
        release_reason=None,
        released_by=None,
        released_at=None,
        last_alive_at=None,
        gmt_create=datetime(2026, 1, 1),
        gmt_modified=datetime(2026, 1, 1),
    )


def _ws_info() -> SimpleNamespace:
    return SimpleNamespace(
        ws_url="wss://proxy.example/proxypass/TARGET@0:20003/api/openclaw/ws",
        target="TARGET@0:20003",
        token="test-token",
        baas_base_url="https://baas.example",
        bot_uuid="BOT-uuid-001",
        tenant="default",
        engine_port=20003,
        expires_at="2099-01-01T00:00:00Z",
        a2a_base_url="",
        a2a_auth="",
    )


def _baas_bot_detail() -> dict:
    return {
        "bot_uuid": "BOT-uuid-001",
        "devices": [
            {
                "device_uuid": "DEVICE-001",
                "status": "ACTIVE",
                "health": "true",
                "provider_type": "baas",
                "provider_device_id": "prov-001",
                "gmt_create": "2026-01-01T00:00:00Z",
            }
        ],
    }


def _publish_record(binding_id: int = 1001, bot_id: str = "bot-1") -> BotPublishRecord:
    return BotPublishRecord(
        id=10,
        source_bot_pk=1,
        source_bot_id=bot_id,
        publish_bot_id=bot_id,
        name="Service Bot",
        owner_id="owner-1",
        permission_owner="owner-1",
        status="success",
        env="dev",
        ext={"binding": {"online": binding_id}},
    )


def _build_stack(
    *,
    record: DeviceBindingRecord | None,
    bot_by_binding: dict | None = None,
    bot_by_entity: dict | None = None,
    bot_by_owner: dict | None = None,
    bot_by_id: dict | None = None,
    collaborators_allowed: set[str] | None = None,
    publish_binding_id: int | None = 1001,
    eval_bindings: list[DeviceBindingRecord] | None = None,
):
    repo = MagicMock()
    repo.get_by_id.return_value = record
    if eval_bindings is not None:
        repo.list_bindings.return_value = (len(eval_bindings), eval_bindings)

    bot_repo = MagicMock()
    bot_repo.get_by_binding_id.return_value = bot_by_binding
    bot_repo.get_by_id_and_entity.return_value = bot_by_entity
    bot_repo.get_by_id_and_owner.return_value = bot_by_owner
    bot_repo.get_by_id.return_value = bot_by_id or bot_by_entity or bot_by_binding

    baas = MagicMock()
    baas.get_ws_info.return_value = _ws_info()
    baas.get_bot.return_value = _baas_bot_detail()

    template_resolver = MagicMock()
    template_resolver.resolve_template.return_value = BaasTemplateResolution(
        template_uid="default", template_uuid="TEMPLATE-1", source="test"
    )
    provider = BaasDeviceService(
        repository=repo,
        baas_service=baas,
        bot_query=bot_repo,
        bot_sync=MagicMock(),
        oss_record_repo=MagicMock(),
        mcp_sync=MagicMock(),
        template_resolver=template_resolver,
        layout_confirmation=MagicMock(),
    )

    collaborator_svc = MagicMock()
    allowed_set = collaborators_allowed or set()
    collaborator_svc.check_collaborator_permission.side_effect = (
        lambda **kwargs: {"has_permission": kwargs["user_id"] in allowed_set}
    )
    provider._get_collaborator_service = lambda: collaborator_svc

    publish_repo = MagicMock()
    publish_repo.get_latest_success_by_source_bot_id.return_value = (
        _publish_record(binding_id=publish_binding_id)
        if publish_binding_id is not None
        else None
    )

    router_service = DeviceServiceRouter(
        repository=repo,
        bot_query=bot_repo,
        providers={
            BAAS_DEVICE_PROVIDER: provider,
            TECLAW_DEVICE_PROVIDER: provider,
        },
        default_provider_key=BAAS_DEVICE_PROVIDER,
        publish_repo=publish_repo,
        bot_repo=bot_repo,
    )
    router_service._get_collaborator_service = lambda: collaborator_svc
    return router_service, provider, baas, collaborator_svc


def _http_client(service: DeviceServiceRouter, actor_id: str) -> TestClient:
    class _TestModule(Module):
        def configure(self, binder):
            binder.bind(DeviceServiceProtocol, to=service)

    user = AuthenticatedUser(
        id=actor_id, staffId=actor_id, operatorName=actor_id, nickName=actor_id
    )
    app = FastAPI()
    app.include_router(devices_router)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_device_connection_user] = lambda: user
    attach_injector(app, Injector([_TestModule()]))
    return TestClient(app)


@pytest.fixture(autouse=True)
def _pin_env(monkeypatch):
    monkeypatch.setattr(dis_mod.env_utils, "get_current_env", lambda: "dev")
    monkeypatch.setattr(
        "agentclaw.community.core.devices.services.baas_connection_guard.env_utils.get_current_env",
        lambda: "dev",
    )


# ---------------------------------------------------------------------------
# Unauthorized access denied on all 4 endpoints without touching upstream BaaS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("provider_name", [BAAS_DEVICE_PROVIDER, TECLAW_DEVICE_PROVIDER])
def test_private_cloud_bot_connection_by_binding_denies_stranger_and_blocks_upstream(
    provider_name,
):
    record = _binding(binding_id=1001, entity_id="owner-1", device_provider=provider_name)
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, collaborator_svc = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="stranger-1")

    with patch(
        "agentclaw.community.core.devices.services.baas_device_service.fetch_baas_ws_info"
    ) as mock_fetch:
        resp = client.get("/api/v1/devices/1001/connection")

    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40301
    assert body["data"] is None
    mock_fetch.assert_not_called()
    baas.get_ws_info.assert_not_called()
    collaborator_svc.check_collaborator_permission.assert_called_once_with(
        bot_id="bot-1",
        owner_id="owner-1",
        user_id="stranger-1",
        required_level=PermissionLevel.MEMBER,
    )


@pytest.mark.parametrize("provider_name", [BAAS_DEVICE_PROVIDER, TECLAW_DEVICE_PROVIDER])
def test_private_cloud_bot_connection_by_bot_denies_stranger_and_blocks_upstream(
    provider_name,
):
    record = _binding(binding_id=1001, entity_id="owner-1", device_provider=provider_name)
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="stranger-1")

    with patch(
        "agentclaw.community.core.devices.services.baas_device_service.fetch_baas_ws_info"
    ) as mock_fetch:
        resp = client.get("/api/v1/devices/bots/bot-1/connection")

    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40301
    assert body["data"] is None
    mock_fetch.assert_not_called()
    baas.get_ws_info.assert_not_called()


def test_private_cloud_bot_instances_by_binding_denies_stranger_and_blocks_upstream():
    record = _binding(binding_id=1001, entity_id="owner-1")
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="stranger-1")

    resp = client.get("/api/v1/devices/1001/instances")

    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40301
    assert body["data"] is None
    baas.get_bot.assert_not_called()


def test_private_cloud_bot_instances_by_bot_denies_stranger_and_blocks_upstream():
    record = _binding(binding_id=1001, entity_id="owner-1")
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="stranger-1")

    resp = client.get("/api/v1/devices/bots/bot-1/instances")

    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40301
    assert body["data"] is None
    baas.get_bot.assert_not_called()


# ---------------------------------------------------------------------------
# Authorized roles: owner, collaborator, public bot, eval sandbox, super_admin
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("actor_id", "public_flag", "collaborators"),
    [
        ("owner-1", "0", set()),
        ("collab-1", "0", {"collab-1"}),
        ("visitor-1", "1", set()),
    ],
)
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/devices/1001/connection",
        "/api/v1/devices/bots/bot-1/connection",
        "/api/v1/devices/1001/instances",
        "/api/v1/devices/bots/bot-1/instances",
    ],
)
def test_authorized_actors_succeed_across_connection_and_instance_endpoints(
    actor_id, public_flag, collaborators, path
):
    record = _binding(binding_id=1001, entity_id="owner-1")
    bot = {
        "bot_id": "bot-1",
        "owner_id": "owner-1",
        "public": public_flag,
        "active_engine": "openclaw",
    }
    service, _, _, _ = _build_stack(
        record=record, bot_by_entity=bot, collaborators_allowed=collaborators
    )
    client = _http_client(service, actor_id=actor_id)

    resp = client.get(path)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["error_code"] == 200
    assert body["data"] is not None


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/devices/1001/instances",
        "/api/v1/devices/bots/bot-1/instances",
    ],
)
def test_super_admin_allowed_for_instance_queries(monkeypatch, path):
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset({"ops-admin"}))
    record = _binding(binding_id=1001, entity_id="owner-1")
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, _, _ = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="ops-admin")

    resp = client.get(path)

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["error_code"] == 200


def test_super_admin_does_not_bypass_private_connection_authorization(monkeypatch):
    monkeypatch.setattr(admin_scopes, "super_admin", lambda: frozenset({"ops-admin"}))
    record = _binding(binding_id=1001, entity_id="owner-1")
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)
    client = _http_client(service, actor_id="ops-admin")

    resp = client.get("/api/v1/devices/1001/connection")

    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40301
    baas.get_ws_info.assert_not_called()


# ---------------------------------------------------------------------------
# Eval sandbox compatibility (device_props.bot_id) & handoff protection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("actor_id", "collaborators", "public_flag", "expect_ok"),
    [
        ("owner-1", set(), "0", True),
        ("collab-1", {"collab-1"}, "0", True),
        ("visitor-1", set(), "1", True),
        ("stranger-1", set(), "0", False),
    ],
)
def test_eval_sandbox_binding_resolves_bot_id_prop_for_authz(
    actor_id, collaborators, public_flag, expect_ok
):
    eval_record = _binding(
        binding_id=2002,
        entity_id="owner-1",
        device_props={"AGENTCLAW_DEFAULT_TAG": "default", "bot_id": "bot-eval"},
    )
    bot = {
        "bot_id": "bot-eval",
        "owner_id": "owner-1",
        "entity_id": "orig-entity",
        "public": public_flag,
        "active_engine": "openclaw",
    }
    service, _, baas, _ = _build_stack(
        record=eval_record,
        bot_by_entity=None,
        bot_by_owner=bot,
        bot_by_id=bot,
        collaborators_allowed=collaborators,
        eval_bindings=[eval_record],
    )
    client = _http_client(service, actor_id=actor_id)

    resp = client.get(
        "/api/v1/devices/bots/bot-eval/connection",
        params={"default_tag": "default"},
    )
    body = resp.json()
    if expect_ok:
        assert resp.status_code == 200
        assert body["success"] is True
        assert body["error_code"] == 200
        baas.get_ws_info.assert_called_once()
    else:
        assert body["success"] is False
        assert body["error_code"] == 40301
        baas.get_ws_info.assert_not_called()


def test_handoff_former_owner_denied_on_baas_connection_and_instances():
    record = _binding(binding_id=1001, entity_id="old-owner", device_props={"bolt_id": "bot-1"})
    bot = {
        "bot_id": "bot-1",
        "owner_id": "new-owner",
        "entity_id": "old-owner",
        "public": "0",
        "active_engine": "openclaw",
    }
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)

    with pytest.raises(InvalidDeviceStatusError):
        service.get_device_connection(binding_id=1001, operator=_operator("old-owner"))
    with pytest.raises(InvalidDeviceStatusError):
        service.get_instances(binding_id=1001, operator=_operator("old-owner"))
    baas.get_ws_info.assert_not_called()
    baas.get_bot.assert_not_called()

    # Current owner succeeds on both surfaces.
    conn = service.get_device_connection(binding_id=1001, operator=_operator("new-owner"))
    assert conn.token == "test-token"
    instances = service.get_instances(binding_id=1001, operator=_operator("new-owner"))
    assert instances["bot_uuid"] == "BOT-uuid-001"


# ---------------------------------------------------------------------------
# Missing binding returns 404 (DeviceNotFoundError) without calling BaaS
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/devices/9999/connection",
        "/api/v1/devices/bots/bot-1/connection",
    ],
)
def test_missing_binding_returns_http_404_and_never_calls_baas(path):
    service, _, baas, _ = _build_stack(record=None, publish_binding_id=9999)
    client = _http_client(service, actor_id="owner-1")

    with patch(
        "agentclaw.community.core.devices.services.baas_device_service.fetch_baas_ws_info"
    ) as mock_fetch:
        resp = client.get(path)

    assert resp.status_code == 404
    body = resp.json()
    assert body["success"] is False
    assert body["error_code"] == 40403
    assert body["data"] is None
    mock_fetch.assert_not_called()
    baas.get_ws_info.assert_not_called()


def test_missing_binding_raises_device_not_found_at_service_layer():
    service, _, baas, _ = _build_stack(record=None)

    with pytest.raises(DeviceNotFoundError):
        service.get_device_connection(binding_id=9999, operator=_operator("owner-1"))

    baas.get_ws_info.assert_not_called()


def test_released_binding_does_not_leak_status_to_unauthorized_caller():
    record = _binding(binding_id=1001, entity_id="owner-1", status="RELEASED")
    bot = {"bot_id": "bot-1", "owner_id": "owner-1", "public": "0", "active_engine": "openclaw"}
    service, _, baas, _ = _build_stack(record=record, bot_by_entity=bot)

    with pytest.raises(InvalidDeviceStatusError) as exc_info:
        service.get_device_connection(binding_id=1001, operator=_operator("stranger-1"))

    assert "released" not in str(exc_info.value).lower()
    baas.get_ws_info.assert_not_called()
