"""Exercise both MCP permission surfaces through HTTP and the real Bot ACL call."""
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, InstanceProvider

from agentclaw.community.adapters.http.dependencies import RequestContext, get_request_context
from agentclaw.community.adapters.http.mcp.router import router as market
from agentclaw.community.adapters.http.openapi_v1.dependencies import require_principal
from agentclaw.community.adapters.http.openapi_v1.skill_sets.router import router as sets
from agentclaw.community.api.mcp_auth_service import MCPAuthServiceProtocol
from agentclaw.community.api.skill_set_management_service import SkillSetManagementServiceProtocol
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.skill_center.services.skill_set_management_service import SkillSetManagementService
from tests.community.adapters.http.openapi_v1.conftest import (
    SeamCollaborators, bind_bot_access_seam, mount_public_error_handlers, user_scoped_client,
)

URL = "/api/mcp/market/permission?server_code=s&user_id=actor"
BOT = {"id": 1, "bot_id": "default", "entity_id": "original", "owner_id": "current"}


@pytest.fixture
def access():
    bots, acl, auth = Mock(), Mock(), Mock()
    bots.get_by_id_and_entity.return_value = BOT
    bots.list_matches_by_legacy_locator.return_value = [BOT]
    acl.can_manage_bot.return_value = True
    auth.check_mcp_permission_detail.return_value = {"has_permission": True}
    service = SkillSetManagementService(
        repository=Mock(), bot_repo=bots, runtime=Mock(), legacy_factory=Mock(),
        passport=Mock(), authorization=acl, audit_log_repo=Mock(), mcp_center=Mock(),
        mcp_auth=auth, mcp_config=Mock(), ext_info_provider=lambda _: None, recovery=Mock(),
    )
    app = mount_public_error_handlers(FastAPI())
    app.include_router(market)
    app.include_router(sets)
    app.dependency_overrides[get_request_context] = lambda: RequestContext(user_id="actor")
    app.dependency_overrides[require_principal] = lambda: {"user_id": "actor"}
    injector = Injector()
    bind_bot_access_seam(injector.binder, collaborators=SeamCollaborators(PermissionLevel.MEMBER))
    injector.binder.bind(SkillSetManagementServiceProtocol, to=InstanceProvider(service))
    injector.binder.bind(MCPAuthServiceProtocol, to=InstanceProvider(auth))
    attach_injector(app, injector)
    return app, bots, acl, auth


def test_market_uses_current_owner_after_acl(access):
    app, bots, acl, auth = access
    response = TestClient(app).get(URL + "&bot_id=default&entity_id=original")
    assert response.status_code == 200
    assert response.json()["owner_id"] == "current"
    bots.get_by_id_and_entity.assert_called_once_with("default", "original")
    acl.can_manage_bot.assert_called_once_with(bot_id="default", owner_id="current", actor_id="actor")
    auth.check_mcp_permission_detail.assert_called_once_with("current", "s")


@pytest.mark.parametrize("status", [403, 404])
def test_market_refuses_unmanaged_or_missing_bot(access, status):
    app, bots, acl, auth = access
    acl.can_manage_bot.return_value = False
    if status == 404:
        bots.get_by_id_and_entity.return_value = None
    assert TestClient(app).get(URL + "&bot_id=default&entity_id=original").status_code == status
    auth.check_mcp_permission_detail.assert_not_called()


def test_market_personal_access(access):
    app, _, _, auth = access
    client = TestClient(app)
    assert client.get(URL.replace("actor", "other")).status_code == 403
    auth.check_mcp_permission_detail.assert_not_called()
    assert client.get(URL).status_code == 200
    auth.check_mcp_permission_detail.assert_called_once_with("actor", "s")


def test_member_cannot_apply_for_owner(access):
    app, _, acl, auth = access
    response = user_scoped_client(app, "actor").post(
        "/openapi/v1/bots/default/skill-sets/2/mcp-permission-requests?owner_id=current",
        json={"reason": "needed"},
    )
    assert response.status_code == 403, response.text
    acl.can_manage_bot.assert_called_once_with(bot_id="default", owner_id="current", actor_id="actor")
    body = response.json()
    assert body["code"] == 403201
    assert body["data"] is None and body["message"] and "request_id" in body
    auth.apply_permission.assert_not_called()
