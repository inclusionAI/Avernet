"""Internal stage object-file endpoints without login or Relay credentials."""

from __future__ import annotations

import json
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.api.task.context_collab_artifact_object_file_service import (
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.task_context.task_artifact.models import (
    content_to_json,
)
from agentclaw.community.di import Injected

router = APIRouter(prefix="/context_collab/artifacts", tags=["task-context-collab"])

_DEFAULT_FILE_TYPE = "application/octet-stream"
_DEFAULT_FILE_NAME = "artifact.bin"


class ContextCollabArtifactDescriptor(BaseModel):
    """The stage-only file contract deliberately contains no legacy attempt."""

    artifact_id: str
    artifact_name: str | None
    task_id: Literal["000000_todo_task"] = "000000_todo_task"
    stage_rollout_id: int
    kind: Literal["file"] = "file"
    content: dict
    created_at: int


@router.post("/object-file", response_model=Envelope[ContextCollabArtifactDescriptor])
@envelope_errors
async def upload_context_collab_artifact_object_file(
    request: Request,
    stage_rollout_id: int = Form(..., gt=0, description="产出 Stage rollout ID"),
    artifact_name: str | None = Form(
        None, description="业务展示名(可选;缺省回落上传文件名)", max_length=255
    ),
    is_final_artifact: str = Form(
        "false", description="是否最终产物(字符串枚举:true|false)"
    ),
    file: UploadFile = File(..., description="产物文件字节"),
    service: ContextCollabArtifactObjectFileServiceProtocol = Injected(
        ContextCollabArtifactObjectFileServiceProtocol
    ),
) -> Envelope[ContextCollabArtifactDescriptor]:
    """Upload into the fixed 000000_todo_task namespace without caller credentials."""
    payload = await file.read()
    record = await run_in_threadpool(
        service.upload_object_file,
        stage_rollout_id=stage_rollout_id,
        artifact_name=artifact_name,
        is_final_artifact=is_final_artifact,
        file_name=file.filename or _DEFAULT_FILE_NAME,
        content_type=file.content_type,
        payload=payload,
    )
    return envelope(
        ContextCollabArtifactDescriptor(
            artifact_id=record.artifact_id,
            artifact_name=record.artifact_name,
            stage_rollout_id=stage_rollout_id,
            content=json.loads(content_to_json(record.content)),
            created_at=record.created_at,
        ),
        request,
    )


@router.get("/{artifact_id}/content")
@envelope_errors
async def download_context_collab_artifact_object_file(
    request: Request,
    artifact_id: str,
    service: ContextCollabArtifactObjectFileServiceProtocol = Injected(
        ContextCollabArtifactObjectFileServiceProtocol
    ),
) -> Response:
    """Download only this API's stage-scoped artifacts, without user login."""
    download = await run_in_threadpool(service.read_object_file, artifact_id)
    content = download.record.content
    file_name = getattr(content, "file_name", _DEFAULT_FILE_NAME) or _DEFAULT_FILE_NAME
    file_type = getattr(content, "file_type", "") or _DEFAULT_FILE_TYPE
    return Response(
        content=download.payload,
        media_type=file_type,
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(file_name),
            "Content-Length": str(len(download.payload)),
        },
    )
