"""Trusted-network DSL task ingress; no login, token or signature required.

Deployment ingress owns access control. Bot IDs attribute frozen task members,
not authenticated callers; tenant/environment remain server-owned.
"""

import json
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentclaw.community.core.task.context_collab.collaboration import (
    CollaborationTaskBridge,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.di import Injected

command_router = APIRouter(tags=["task-context-collab"])
router = APIRouter(prefix="/context", tags=["task-context-collab"])
legacy_router = APIRouter(prefix="/dsl", tags=["task-context-collab"])

router.include_router(command_router)
legacy_router.include_router(command_router)


class TaskIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    collet_id: int | None = Field(default=None, gt=0)
    bot_id: str = Field(min_length=1, max_length=256)
    task_id: str = Field(min_length=1, max_length=128)
    attempt_id: str = Field(min_length=1, max_length=128)
    request_id: str = Field(min_length=1, max_length=128)


class TaskCommand(TaskIdentity):
    event: Literal[
        "read_dependencies",
        "report_final",
        "report_error",
        "report_blocked",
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


@command_router.post("/commands")
@envelope_errors
async def task_command(
    request: Request,
    service: CollaborationTaskBridge = Injected(CollaborationTaskBridge),  # noqa: B008
):
    command = await bounded_body(request, TaskCommand)
    result = await service.invoke({"kind": "command", **command})
    return envelope(result, request)


@command_router.post("/artifacts")
@envelope_errors
async def task_artifact(
    request: Request,
    service: CollaborationTaskBridge = Injected(CollaborationTaskBridge),  # noqa: B008
):
    command = await bounded_body(request, TaskArtifact)
    result = await service.invoke({"kind": "artifact", **command})
    return envelope(result, request)
