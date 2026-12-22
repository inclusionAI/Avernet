"""Tests for skill_auth API router."""
from contextlib import contextmanager
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.dependencies import RequestContext, get_request_context
from agentclaw.community.adapters.http.skill_center.skill_auth import router as skill_auth_router
from agentclaw.community.adapters.http.skill_center.schemas import (
    SkillPermissionResponse,
    ApplySkillPermissionResponse,
    SkillSetPermissionResponse,
    ApplySkillSetPermissionResponse,
    BotPermissionResponse,
    ApplyBotPermissionResponse,
)
from agentclaw.community.core.skill_center.services.skill_auth_service import SkillAuthService


@pytest.fixture
def mock_ctx():
    ctx = RequestContext(user_id="user_001", bot_id="default")
    return ctx


@pytest.fixture
def mock_svc():
    """Shared MagicMock service. Tests configure return_value/side_effect on it."""
    return MagicMock(spec=SkillAuthService)


@pytest.fixture
def client(mock_ctx, mock_svc):
    app = FastAPI()
    app.include_router(skill_auth_router)
    app.dependency_overrides[get_request_context] = lambda: mock_ctx

    class _TestModule(Module):
        def configure(self, binder):
            from agentclaw.community.api.skill_auth_service import SkillAuthServiceProtocol
            binder.bind(SkillAuthService, to=mock_svc)
            binder.bind(SkillAuthServiceProtocol, to=mock_svc)

    injector = Injector([_TestModule()])
    attach_injector(app, injector)
    return TestClient(app, raise_server_exceptions=False)


@contextmanager
def _patch_svc(mock_svc):
    """Backward-compat shim: yields an object whose .return_value is mock_svc."""
    class _Stub:
        return_value = mock_svc
    yield _Stub


# ==================== check_skill_permission ====================

class TestCheckSkillPermission:
    def test_success(self, client, mock_svc):
        result = SkillPermissionResponse(
            skill_id="sk1", skill_name="skill one", authorized=True, mcp_details={}
        )
        if True:
            mock_svc.check_skill_permission.return_value = result
            resp = client.get("/api/skill/permission?skill_id=sk1")
        assert resp.status_code == 200

    def test_value_error_returns_404(self, client, mock_svc):
        if True:
            mock_svc.check_skill_permission.side_effect = ValueError("not found")
            resp = client.get("/api/skill/permission?skill_id=sk_missing")
        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"]

    def test_unexpected_error_returns_500(self, client, mock_svc):
        if True:
            mock_svc.check_skill_permission.side_effect = RuntimeError("boom")
            resp = client.get("/api/skill/permission?skill_id=sk1")
        assert resp.status_code == 500

    def test_missing_skill_id_returns_422(self, client):
        resp = client.get("/api/skill/permission")
        assert resp.status_code == 422


# ==================== apply_skill_permission ====================

class TestApplySkillPermission:
    def test_success(self, client, mock_svc):
        result = ApplySkillPermissionResponse(
            skill_id="sk1", skill_name="skill one", all_authorized=True, apply_results={}
        )
        if True:
            mock_svc.apply_skill_permission.return_value = result
            resp = client.post(
                "/api/skill/permission/apply",
                json={"skill_id": "sk1", "reason": "testing"}
            )
        assert resp.status_code == 200

    def test_value_error_returns_404(self, client, mock_svc):
        if True:
            mock_svc.apply_skill_permission.side_effect = ValueError("missing skill")
            resp = client.post(
                "/api/skill/permission/apply",
                json={"skill_id": "sk_missing", "reason": "testing"}
            )
        assert resp.status_code == 404

    def test_unexpected_error_returns_500(self, client, mock_svc):
        if True:
            mock_svc.apply_skill_permission.side_effect = RuntimeError("db error")
            resp = client.post(
                "/api/skill/permission/apply",
                json={"skill_id": "sk1", "reason": "testing"}
            )
        assert resp.status_code == 500


# ==================== check_skill_set_permission ====================

class TestCheckSkillSetPermission:
    def test_success(self, client, mock_svc):
        result = SkillSetPermissionResponse(
            skill_set_id="ss1", authorized=True, skills={}, mcp_summary={}
        )
        if True:
            mock_svc.check_skill_set_permission.return_value = result
            resp = client.get("/api/skill/set/permission?skill_set_id=ss1")
        assert resp.status_code == 200

    def test_not_found(self, client, mock_svc):
        if True:
            mock_svc.check_skill_set_permission.side_effect = ValueError("not found")
            resp = client.get("/api/skill/set/permission?skill_set_id=ss_missing")
        assert resp.status_code == 404

    def test_missing_param_returns_422(self, client):
        resp = client.get("/api/skill/set/permission")
        assert resp.status_code == 422


# ==================== apply_skill_set_permission ====================

class TestApplySkillSetPermission:
    def test_success(self, client, mock_svc):
        result = ApplySkillSetPermissionResponse(
            skill_set_id="ss1", all_authorized=True, skills={}, apply_results={}
        )
        if True:
            mock_svc.apply_skill_set_permission.return_value = result
            resp = client.post(
                "/api/skill/set/permission/apply",
                json={"skill_set_id": "ss1", "reason": "testing"}
            )
        assert resp.status_code == 200

    def test_error_500(self, client, mock_svc):
        if True:
            mock_svc.apply_skill_set_permission.side_effect = RuntimeError("fail")
            resp = client.post(
                "/api/skill/set/permission/apply",
                json={"skill_set_id": "ss1", "reason": "testing"}
            )
        assert resp.status_code == 500


# ==================== check_bot_permission ====================

class TestCheckBotPermission:
    def test_success(self, client, mock_svc):
        result = BotPermissionResponse(bot_id="bot1", authorized=True, mcp_details={})
        if True:
            mock_svc.check_bot_permission.return_value = result
            resp = client.get("/api/skill/bot/permission?bot_id=bot1")
        assert resp.status_code == 200

    def test_not_found(self, client, mock_svc):
        if True:
            mock_svc.check_bot_permission.side_effect = ValueError("bot not found")
            resp = client.get("/api/skill/bot/permission?bot_id=bot_missing")
        assert resp.status_code == 404

    def test_error_500(self, client, mock_svc):
        if True:
            mock_svc.check_bot_permission.side_effect = RuntimeError("crash")
            resp = client.get("/api/skill/bot/permission?bot_id=bot1")
        assert resp.status_code == 500


# ==================== apply_bot_permission ====================

class TestApplyBotPermission:
    def test_success(self, client, mock_svc):
        result = ApplyBotPermissionResponse(bot_id="bot1", all_authorized=True, apply_results={})
        if True:
            mock_svc.apply_bot_permission.return_value = result
            resp = client.post(
                "/api/skill/bot/permission/apply",
                json={"bot_id": "bot1", "reason": "testing"}
            )
        assert resp.status_code == 200

    def test_not_found(self, client, mock_svc):
        if True:
            mock_svc.apply_bot_permission.side_effect = ValueError("no bot")
            resp = client.post(
                "/api/skill/bot/permission/apply",
                json={"bot_id": "bot_missing", "reason": "testing"}
            )
        assert resp.status_code == 404

    def test_error_500(self, client, mock_svc):
        if True:
            mock_svc.apply_bot_permission.side_effect = Exception("unexpected")
            resp = client.post(
                "/api/skill/bot/permission/apply",
                json={"bot_id": "bot1", "reason": "testing"}
            )
        assert resp.status_code == 500


@pytest.mark.parametrize("scope, key", [("set", "skill_set_id"), ("bot", "bot_id")])
def test_transferred_bot_checks_owner_and_refuses_proxy_application(client, mock_svc, scope, key):
    bots, sets, auth, acl, center = (MagicMock() for _ in range(5))
    bot = dict(id=1, bot_id="default", entity_id="original-creator", owner_id="true-owner")
    bots.list_matches_by_legacy_locator.return_value = []
    bots.get_unique_by_id.return_value = bot
    bots.get_by_id_and_entity.return_value = bot
    row = dict(id="1", user_id="original-creator", bolt_id="default")
    sets.get_by_id.return_value = row
    sets.list_all.return_value = [row, {**row, "id": "2", "user_id": "other", "is_builtin": True}]
    sets.get_skills_in_set.return_value = [{"id": "3", "name": "skill", "mcp_dependencies": [{"code": "weather"}]}]
    sets.get_mcp_servers_in_set.return_value = []
    auth.check_mcp_permission_detail.return_value = {
        "has_permission": True, "access_level": "PUBLIC", "tool_permissions": {},
    }
    acl.can_manage_bot.return_value = True
    svc = SkillAuthService(MagicMock(), sets, MagicMock(), center, auth, bots, acl)
    op = "skill_set" if scope == "set" else "bot"
    for action in ("check", "apply"):
        method = f"{action}_{op}_permission"
        getattr(mock_svc, method).side_effect = getattr(svc, method)
    path = f"/api/skill/{scope}/permission"
    params = {key: "1" if scope == "set" else "default", "owner_id": "user_001", "user_id": "true-owner"}
    assert client.get(path, params=params).status_code == 200
    auth.check_mcp_permission_detail.assert_called_once_with("true-owner", "weather")
    sets.get_skills_in_set.assert_called_once_with("1")
    acl.can_manage_bot.assert_called_once_with(bot_id="default", owner_id="true-owner", actor_id="user_001")
    if scope == "set":
        bots.get_by_id_and_entity.assert_called_once_with("default", "original-creator")
    else:
        sets.list_all.assert_called_once_with(user_id="original-creator", bolt_id="default")
    response = client.post(path + "/apply", json=params)
    assert response.status_code == 403
    assert response.json()["detail"] == "需由 Bot 所有者本人申请 MCP 权限"
    auth.apply_permission.assert_not_called()
    acl.can_manage_bot.return_value = False
    assert client.get(path, params=params).status_code == 403
    assert client.post(path + "/apply", json=params).status_code == 403
    auth.apply_permission.assert_not_called()
    auth.check_mcp_permission_detail.assert_called_once()
    acl.can_manage_bot.return_value = True
    client.app.dependency_overrides[get_request_context] = lambda: RequestContext(user_id="true-owner", bot_id="default")
    center.get_mcp_detail.return_value = {"accessLevel": "PUBLIC", "tools": []}
    auth.apply_permission.return_value = {"success": True}
    assert client.post(path + "/apply", json=params).status_code == 200
    assert auth.apply_permission.call_args.kwargs["staff_no"] == "true-owner"


@pytest.mark.asyncio
@pytest.mark.parametrize("prefix", ["/api/skillsets", "/openapi/v1/bots/b/skill-sets"])
async def test_owner_required_error_on_both_http_surfaces(prefix):
    from fastapi import Request
    from agentclaw.community.adapters.http.app import _domain_error_handler
    from agentclaw.community.core.skill_center.errors import McpOwnerRequiredError

    request = Request({"type": "http", "method": "POST", "path": prefix + "/1/mcp-permission-requests",
                       "headers": [], "query_string": b""})
    response = await _domain_error_handler(request, McpOwnerRequiredError())
    assert response.status_code == 403
    assert "需由 Bot 所有者本人申请 MCP 权限" in response.body.decode()


def test_missing_bot_preserves_legacy_detail_for_check_and_apply(client, mock_svc):
    bots = MagicMock()
    bots.list_matches_by_legacy_locator.return_value = []
    bots.get_unique_by_id.return_value = None
    auth, acl = MagicMock(), MagicMock()
    svc = SkillAuthService(MagicMock(), MagicMock(), MagicMock(), MagicMock(), auth, bots, acl)
    mock_svc.check_bot_permission.side_effect = svc.check_bot_permission
    mock_svc.apply_bot_permission.side_effect = svc.apply_bot_permission
    path = "/api/skill/bot/permission"
    for response in (
        client.get(path, params={"bot_id": "missing"}),
        client.post(path + "/apply", json={"bot_id": "missing"}),
    ):
        assert response.status_code == 404
        assert response.json()["detail"] == "No skill_set found for bot: missing"
    acl.can_manage_bot.assert_not_called()
    assert not auth.mock_calls
