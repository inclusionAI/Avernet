"""Qualified knowledge identity preserves the normal default and HTTP contract."""
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.knowledge_management.auth import (
    KnowledgeAuthPlugin,
    get_knowledge_user,
)
from agentclaw.community.core.auth.models import AuthenticatedIdentity
from agentclaw.community.di.modules.knowledge_management_module import KnowledgeManagementModule
from agentclaw.community.di.profile import DeployProfile
from agentclaw.community.plugin_api.auth import AuthPlugin


@pytest.mark.parametrize("profile", [DeployProfile.TEST, DeployProfile.LOCAL_K8S])
def test_default_binding_uses_existing_auth(profile):
    auth = object()
    injector = Injector([KnowledgeManagementModule(profile)], auto_bind=False)
    injector.binder.bind(AuthPlugin, to=auth)
    assert injector.get(KnowledgeAuthPlugin) is auth


def test_qualified_override_does_not_replace_shared_auth():
    normal = AsyncMock(spec=AuthPlugin)
    knowledge = AsyncMock(spec=AuthPlugin)
    for auth, staff_id in ((normal, "normal-user"), (knowledge, "knowledge-user")):
        auth.resolve_user_from_request.return_value = AuthenticatedIdentity(
            id=staff_id, staffId=staff_id, operatorName=staff_id, nickName=staff_id,
        )
    injector = Injector([KnowledgeManagementModule(DeployProfile.TEST)], auto_bind=False)
    injector.binder.bind(AuthPlugin, to=normal)
    injector.binder.bind(KnowledgeAuthPlugin, to=knowledge)
    app = FastAPI()
    attach_injector(app, injector)

    @app.get("/knowledge")
    async def knowledge_route(user=Depends(get_knowledge_user)):
        return user.staffId

    @app.get("/normal")
    async def normal_route(user=Depends(get_current_user)):
        return user.staffId

    with TestClient(app) as client:
        assert client.get("/knowledge").json() == "knowledge-user"
        assert client.get("/normal").json() == "normal-user"
    normal.resolve_user_from_request.assert_awaited_once()
    knowledge.resolve_user_from_request.assert_awaited_once()
