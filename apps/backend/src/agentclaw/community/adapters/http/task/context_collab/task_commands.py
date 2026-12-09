"""Existing collaboration delivery's signed Bot-only skill bridge.

No SSO fallback, no caller/tenant fields in the body, no legacy report rewrite.
"""

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentclaw.community.adapters.http.task.commission_a2a_auth import (
    require_commission_bot,
)
from agentclaw.community.core.gateway_principal import GatewayBot
from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationTaskBridge,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.di import Injected
from agentclaw.community.utils.avernet_tenant import avernet_tenant_scope

router = APIRouter(prefix="/dsl", tags=["task-context-collab"])


class TaskIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collet_id: int = Field(gt=0)
    task_id: str = Field(min_length=1, max_length=128)
    attempt_id: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)


class TaskCommand(TaskIdentity):
    event: Literal[
        "read_dependencies",
        "report_final",
        "report_error",
        "propose_next",
        "propose_finish",
    ]
    payload: dict


class TaskArtifact(TaskIdentity):
    name: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1, max_length=32768)


async def bounded_body(request, model):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 65536:
            raise HTTPException(413, "Task command is too large")
    try:
        return model.model_validate(json.loads(body)).model_dump()
    except (ValueError, UnicodeDecodeError, ValidationError) as error:
        raise HTTPException(422, "Invalid task command") from error


@router.post("/commands", openapi_extra={"x-avernet-security": {"bot": "required"}})
@envelope_errors
async def task_command(
    request: Request,
    bot: GatewayBot = Depends(require_commission_bot),
    service: CollaborationTaskBridge = Injected(CollaborationTaskBridge),  # noqa: B008
):
    command = await bounded_body(request, TaskCommand)
    with avernet_tenant_scope(bot.tenant):
        result = await service.invoke(
            bot.bot_uuid, bot.owner_id, {"kind": "command", **command}
        )
    return envelope(result, request)


@router.post("/artifacts", openapi_extra={"x-avernet-security": {"bot": "required"}})
@envelope_errors
async def task_artifact(
    request: Request,
    bot: GatewayBot = Depends(require_commission_bot),
    service: CollaborationTaskBridge = Injected(CollaborationTaskBridge),  # noqa: B008
):
    command = await bounded_body(request, TaskArtifact)
    with avernet_tenant_scope(bot.tenant):
        result = await service.invoke(
            bot.bot_uuid, bot.owner_id, {"kind": "artifact", **command}
        )
    return envelope(result, request)
