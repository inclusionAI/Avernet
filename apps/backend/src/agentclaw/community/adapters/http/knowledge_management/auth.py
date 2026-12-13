"""Knowledge HTTP identity; deployments may override only this qualified binding."""

from typing import Annotated

from fastapi import Request

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.auth.models import AuthenticatedUser
from agentclaw.community.di import Injected
from agentclaw.community.plugin_api.auth import AuthPlugin


KnowledgeAuthPlugin = Annotated[AuthPlugin, "knowledge-browser"]


async def get_knowledge_user(
    request: Request,
    auth_plugin: KnowledgeAuthPlugin = Injected(KnowledgeAuthPlugin),
) -> AuthenticatedUser:
    return await get_current_user(request=request, auth_plugin=auth_plugin)
