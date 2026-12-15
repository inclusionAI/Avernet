"""Endpoint tests for public local Bot routes."""
from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
from agentclaw.community.adapters.desktop_inventory import (
    DesktopInventoryAdapter,
)
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.local.router import router
from agentclaw.community.api.local_bot_workflow_service import (
    LocalBotWorkflowServiceProtocol,
)
from agentclaw.community.core.bot_inventory.adapters.noop_business_space import (
    NoopBusinessSpaceContext,
)
from agentclaw.community.core.bot_inventory.protocols import (
    BusinessSpaceContextProtocol,
    DesktopBotInventoryPort,
)
from agentclaw.community.core.bot_inventory.services.local_bot_workflow import (
    LocalBotWorkflowService,
)
from agentclaw.community.core.bot_inventory.services.owner_relationship_repair import (
    OwnerRelationshipRepairer,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.plugin_api.auth_relationship import AuthRelationshipPlugin
from agentclaw.community.plugin_api.passport import PassportPlugin
from fastapi import FastAPI
from fastapi_injector import attach_injector
from injector import Injector, Module
from tests.community.adapters.http.openapi_v1.conftest import (
    mount_public_error_handlers,
    user_scoped_client,
)

LOCAL = {
    "bot_id": "l1",
    "bot_name": "Local",
    "bot_desc": "local bot",
    "active_engine": "openclaw",
    "bot_type": "desktop",
    "status": "ACTIVE",
    "owner_id": "u1",
    "machine_id": "m1",
}


@pytest.fixture
def desktop_service():
    svc = MagicMock()
    svc.list_user_bots.return_value = [LOCAL]
    svc.apply_passport_before_create.return_value = {
        "need_authorization": True,
        "bot_id": "l2",
        "iframe_url": "https://passport/iframe",
        "redirect_url": "https://passport/redirect",
    }
    svc.restart.return_value = {"bot_id": "l1", "status": "PENDING"}
    svc.delete.return_value = {"bot_id": "l1"}
    svc.open_folder.return_value = {"bot_id": "l1"}
    svc.list_devices.return_value = (1, [{"machine_id": "m1", "machine_name": "Mac", "status": "ACTIVE"}])
    svc.list_directory.return_value = {"name": "Desktop", "children": []}
    svc.create_after_authorization.return_value = {**LOCAL, "agent_code": "ac-1"}
    relationship_state: dict[tuple[str, str], dict] = {}

    def _read_state(*, bot_id, user_id):
        return relationship_state.get((user_id, bot_id))

    def _write_state(*, bot_id, user_id, state):
        relationship_state[(user_id, bot_id)] = dict(state)

    svc.read_owner_relationship_repair_state.side_effect = _read_state
    svc.write_owner_relationship_repair_state.side_effect = _write_state
    return svc


@pytest.fixture
def passport():
    svc = MagicMock()
    svc.query_auth_status.return_value = {"status": "ISSUED"}
    return svc


@pytest.fixture
def auth_rel():
    return MagicMock()


@pytest.fixture
def client(desktop_service, passport, auth_rel):
    desktop = DesktopInventoryAdapter(desktop_service)
    class _M(Module):
        def configure(self, binder):
            space = NoopBusinessSpaceContext()
            workflow = LocalBotWorkflowService(
                desktop_service=desktop,
                business_space=space,
                passport_plugin=passport,
                auth_relationship_plugin=auth_rel,
                owner_relationship_repairer=OwnerRelationshipRepairer(
                    desktop_service=desktop,
                    auth_relationship_plugin=auth_rel,
                    retry_delays=(0.0, 0.0),
                ),
            )
            binder.bind(DesktopBotInventoryPort, to=desktop_service)
            binder.bind(BusinessSpaceContextProtocol, to=space)
            binder.bind(PassportPlugin, to=passport)
            binder.bind(AuthRelationshipPlugin, to=auth_rel)
            binder.bind(LocalBotWorkflowServiceProtocol, to=workflow)

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_principal] = lambda: {"user_id": "u1"}
    attach_injector(app, Injector([_M()]))
    mount_public_error_handlers(app)
    return user_scoped_client(app, "u1")


def _ok(resp):
    body = resp.json()
    assert resp.status_code == 200, body
    assert body["code"] == 200000
    return body["data"]


@pytest.mark.parametrize("error_type", [BaasServiceError, BaasTransientServiceError])
def test_restart_baas_failure_returns_upstream_error(client, desktop_service, error_type):
    desktop_service.restart.side_effect = error_type("private upstream detail")

    response = client.post("/openapi/v1/bots/l1/local/restart")

    assert response.status_code == 502
    assert "private upstream detail" not in response.text
    desktop_service.verify_ownership.assert_called_once_with(bot_id="l1", user_id="u1")
    desktop_service.restart.assert_called_once_with(bot_id="l1", user_id="u1")


@pytest.mark.parametrize("failure", ["status", "timeout"])
def test_restart_transport_failure_returns_upstream_error(client, desktop_service, failure):
    request = httpx.Request("POST", "https://baas.test/api/v1/bots/device1/update")
    if failure == "status":
        error = httpx.HTTPStatusError(
            "private upstream detail", request=request,
            response=httpx.Response(503, request=request),
        )
    else:
        error = httpx.ReadTimeout("private upstream detail", request=request)
    desktop_service.restart.side_effect = error

    response = client.post("/openapi/v1/bots/l1/local/restart")

    assert response.status_code == 502
    assert "private upstream detail" not in response.text


def test_list_local_bots(client):
    data = _ok(client.get("/openapi/v1/bots/local"))

    assert data["total"] == 1
    assert data["items"][0]["bot_id"] == "l1"



def test_list_local_devices(client, desktop_service):
    data = _ok(client.get("/openapi/v1/bots/local/devices", params={"page": 1, "page_size": 10}))

    assert data["total"] == 1
    assert data["items"][0]["machine_id"] == "m1"
    assert data["items"][0]["machine_name"] == "Mac"
    assert data["items"][0]["status"] == "ACTIVE"
    desktop_service.list_devices.assert_called_once_with(
        user_id="u1",
        page=1,
        page_size=10,
        status=None,
    )


def test_list_local_device_files(client, desktop_service):
    data = _ok(
        client.get(
            "/openapi/v1/bots/local/devices/m1/files",
            params={"dir": "~/Desktop"},
        )
    )

    assert data == {"name": "Desktop", "children": []}
    desktop_service.list_directory.assert_called_once_with(
        machine_id="m1",
        dir="~/Desktop",
    )

def test_create_local_bot_returns_pending_authorization(client, desktop_service):
    resp = client.post(
        "/openapi/v1/bots/local",
        json={"bot_name": "Local 2", "machine_id": "m1", "engine": "openclaw"},
    )

    body = resp.json()
    assert resp.status_code == 202, body
    assert body["code"] == 202000
    assert body["data"]["bot_id"] == "l2"
    assert desktop_service.apply_passport_before_create.call_args.kwargs["user_id"] == "u1"


def test_create_local_hermes_uses_the_formal_desktop_workflow(client, desktop_service):
    response = client.post(
        "/openapi/v1/bots/local",
        json={"bot_name": "Hermes", "machine_id": "m1", "engine": "hermes"},
    )

    assert response.status_code == 202, response.text
    assert desktop_service.apply_passport_before_create.call_args.kwargs == {
        "bot": {"bot_name": "Hermes", "bot_desc": None},
        "user_id": "u1",
        "machine_id": "m1",
        "mount_path": None,
        "avatar_url": None,
        "engine_type": "hermes",
    }


def test_create_local_bot_rejects_non_personal_space(client):
    resp = client.post(
        "/openapi/v1/bots/local",
        headers={"X-Space-Id": "team:1"},
        json={"bot_name": "Local 2", "machine_id": "m1", "engine": "openclaw"},
    )

    assert resp.status_code == 404


def test_local_auth_status_completes_creation(client, auth_rel):
    data = _ok(
        client.get(
            "/openapi/v1/bots/l1/local/auth-status",
            params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
        )
    )

    assert data["status"] == "ISSUED"
    assert data["bot"]["bot_id"] == "l1"
    assert data["relationship_pending"] is False
    assert data["relationship_degraded"] is False
    auth_rel.create_relationship.assert_called_once()


def test_local_auth_status_acks_bot_on_relationship_write_failure(client, auth_rel):
    auth_rel.create_relationship.side_effect = RuntimeError("relationship write failed")

    response = client.get(
        "/openapi/v1/bots/l1/local/auth-status",
        params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
    )

    assert response.status_code == 200
    data = _ok(response)
    assert data["status"] == "ISSUED"
    assert data["bot"]["bot_id"] == "l1"
    assert data["relationship_pending"] is True
    assert data["relationship_degraded"] is False
    # First attempt failed; the background repair consumed the remaining budget.
    assert auth_rel.create_relationship.call_count >= 1


def test_local_auth_status_rejects_missing_agent_code(client, desktop_service, auth_rel):
    desktop_service.create_after_authorization.return_value = dict(LOCAL)

    response = client.get(
        "/openapi/v1/bots/l1/local/auth-status",
        params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
    )

    assert response.status_code == 502
    assert response.json()["code"] == 502000
    auth_rel.create_relationship.assert_not_called()


def test_local_auth_status_acks_bot_on_empty_relationship_result(client, auth_rel):
    auth_rel.create_relationship.return_value = None

    response = client.get(
        "/openapi/v1/bots/l1/local/auth-status",
        params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
    )

    assert response.status_code == 200
    data = _ok(response)
    assert data["status"] == "ISSUED"
    assert data["bot"]["bot_id"] == "l1"
    assert data["relationship_pending"] is True


def test_local_auth_status_repairs_relationship_after_transient_failure(
    client, auth_rel
):
    auth_rel.create_relationship.side_effect = [
        RuntimeError("relationship write failed"),
        {"auth_id": 1},
    ]

    first = _ok(
        client.get(
            "/openapi/v1/bots/l1/local/auth-status",
            params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
        )
    )
    assert first["relationship_pending"] is True

    second = _ok(
        client.get(
            "/openapi/v1/bots/l1/local/auth-status",
            params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
        )
    )
    assert second["relationship_pending"] is False
    assert second["relationship_degraded"] is False
    assert auth_rel.create_relationship.call_count == 2


def test_local_auth_status_marks_relationship_degraded_after_max_attempts(
    client, auth_rel
):
    auth_rel.create_relationship.side_effect = RuntimeError("still unavailable")

    _ok(
        client.get(
            "/openapi/v1/bots/l1/local/auth-status",
            params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
        )
    )
    data = _ok(
        client.get(
            "/openapi/v1/bots/l1/local/auth-status",
            params={"bot_name": "Local", "machine_id": "m1", "engine": "openclaw"},
        )
    )

    assert data["relationship_pending"] is False
    assert data["relationship_degraded"] is True
    assert data["relationship_degraded_reason"]
    assert auth_rel.create_relationship.call_count == 3


def test_restart_and_open_folder_verify_ownership(client, desktop_service):
    assert _ok(client.post("/openapi/v1/bots/l1/local/restart"))["bot_id"] == "l1"
    assert _ok(client.post("/openapi/v1/bots/l1/local/open-folder", json={"folder_path": "src"}))["bot_id"] == "l1"
    assert desktop_service.verify_ownership.call_count == 2
