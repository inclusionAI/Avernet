"""Bot-facing Todo completion, artifact reporting, and file upload routes."""

from __future__ import annotations

from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import (
    APIRouter,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, model_validator

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope
from agentclaw.community.adapters.http.openapi_v1.errors import UserIdMismatchError
from agentclaw.community.adapters.http.openapi_v1.responses import (
    envelope,
    envelope_errors,
)
from agentclaw.community.adapters.http.openapi_v1.task.todos.schemas import (
    TodoArtifactRecordResponse,
)
from agentclaw.community.api.task.todo_artifact_query_service import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.api.task.todo_artifact_service import (
    TodoArtifactServiceProtocol,
)
from agentclaw.community.adapters.http.task.todos.bot_viewer import (
    normalize_bot_viewer,
    resolve_bot_viewer_actor,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.spaces.protocols import SpaceAccessServiceProtocol
from agentclaw.community.core.task.todos.artifact_models import TodoArtifactRecord
from agentclaw.community.core.task.todos.models import MAX_BOT_ID_LENGTH
from agentclaw.community.core.task.todos.source_models import TodoSourceSnapshot
from agentclaw.community.di import Injected
from agentclaw.community.plugin_api.auth import AuthPlugin

router = APIRouter(
    prefix="/api/v1/collaboration/tasks/todos",
    tags=["todo-artifacts"],
)

ExecutionToken = Annotated[
    str,
    Header(
        min_length=1,
        alias="X-Todo-Execution-Token",
        description="Credential issued for the active Todo execution.",
    ),
]
OptionalExecutionToken = Annotated[
    str | None,
    Header(
        min_length=1,
        alias="X-Todo-Execution-Token",
        description="Credential issued for the active Todo execution.",
    ),
]


class ReportTodoArtifactRequest(BaseModel):
    todo_execution_id: str = Field(min_length=1, max_length=64)
    execution_id: str | None = Field(default=None, min_length=1, max_length=64)
    collab_context_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description="Deprecated and ignored; the Backend derives Context from the execution.",
    )
    artifact_name: str = Field(min_length=1, max_length=256)
    kind: Literal["text", "url_link", "code"]
    content: dict[str, object]
    is_final_artifact: bool = False

    @model_validator(mode="before")
    @classmethod
    def normalize_execution_id(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        todo_execution_id = data.get("todo_execution_id")
        legacy_execution_id = data.get("execution_id")
        if todo_execution_id and legacy_execution_id:
            if todo_execution_id != legacy_execution_id:
                raise ValueError("todo_execution_id and legacy execution_id must match")
            return data
        if legacy_execution_id:
            return {**data, "todo_execution_id": legacy_execution_id}
        return data


class CompleteTodoRequest(BaseModel):
    todo_execution_id: str = Field(min_length=1, max_length=64)
    execution_id: str | None = Field(default=None, min_length=1, max_length=64)
    collab_context_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        description="Deprecated and ignored; the Backend derives Context from the execution.",
    )
    summary: str | None = Field(
        default=None,
        min_length=1,
        max_length=4000,
        description="Optional completion summary recorded with the task.completed event.",
    )
    result: dict[str, object] = Field(
        default_factory=dict,
        description="Optional structured completion content owned by the executing Skill.",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_execution_id(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        todo_execution_id = data.get("todo_execution_id")
        legacy_execution_id = data.get("execution_id")
        if todo_execution_id and legacy_execution_id:
            if todo_execution_id != legacy_execution_id:
                raise ValueError("todo_execution_id and legacy execution_id must match")
            return data
        if legacy_execution_id:
            return {**data, "todo_execution_id": legacy_execution_id}
        return data


class CompleteTodoResponse(BaseModel):
    accepted: bool = True
    todo_id: str
    todo_execution_id: str


class TodoSourceResponse(BaseModel):
    source_type: Literal["manual", "dima"]
    source_import_mode: Literal["manual", "automatic"] | None = None
    source_metadata: dict[str, str] = Field(default_factory=dict)
    source_url: str | None = None

    @classmethod
    def from_record(cls, record: TodoSourceSnapshot) -> "TodoSourceResponse":
        return cls(
            source_type=record.source_type,
            source_import_mode=record.source_import_mode,
            source_metadata=record.source_metadata,
            source_url=record.source_url,
        )


def _store_todo_artifact_file(
    service: TodoArtifactServiceProtocol,
    *,
    todo_id: str,
    todo_execution_id: str,
    execution_token: str,
    artifact_name: str | None,
    file_name: str,
    content_type: str | None,
    payload: bytes,
    is_final_artifact: bool,
) -> TodoArtifactRecord:
    """Call the deliberately synchronous Todo artifact storage contract."""
    return service.upload_file(
        todo_id=todo_id,
        todo_execution_id=todo_execution_id,
        execution_token=execution_token,
        artifact_name=artifact_name,
        file_name=file_name,
        content_type=content_type,
        payload=payload,
        is_final_artifact=is_final_artifact,
    )


def _resolve_todo_execution_id(
    *, todo_execution_id: str | None, execution_id: str | None
) -> str:
    if todo_execution_id and execution_id and todo_execution_id != execution_id:
        raise HTTPException(
            status_code=422,
            detail="todo_execution_id and legacy execution_id must match",
        )
    resolved = todo_execution_id or execution_id
    if not resolved:
        raise HTTPException(status_code=422, detail="todo_execution_id is required")
    return resolved


async def _internal_artifact_actor(
    *,
    request: Request,
    user_id: str | None,
    auth_plugin: AuthPlugin,
) -> str:
    if not user_id:
        raise HTTPException(status_code=422, detail="user_id is required")
    user = await get_current_user(request=request, auth_plugin=auth_plugin)
    if user.staffId != user_id:
        raise UserIdMismatchError(
            f"named user_id does not match authenticated owner {user.staffId}"
        )
    return user.staffId


async def _resolve_artifact_actor(
    *,
    request: Request,
    todo_id: str,
    user_id: str | None,
    viewer_author_type: str | None,
    viewer_author_id: str | None,
    auth_plugin: AuthPlugin,
    bot_repository: BotRepository,
    todo_repository: TodoRepositoryProtocol,
    space_access: SpaceAccessServiceProtocol,
) -> str:
    if viewer_author_type is not None or viewer_author_id is not None:
        normalized_bot_id = normalize_bot_viewer(
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
        )
        todo = await run_in_threadpool(  # allow-run-in-threadpool
            todo_repository.get_todo, todo_id=todo_id
        )
        return await run_in_threadpool(
            resolve_bot_viewer_actor,
            viewer_author_id=normalized_bot_id,
            space_id=todo.space_id,
            bot_repository=bot_repository,
            space_access=space_access,
        )
    return await _internal_artifact_actor(
        request=request, user_id=user_id, auth_plugin=auth_plugin
    )


def _execution_read_requested(
    *, todo_execution_id: str | None, execution_token: str | None
) -> bool:
    return todo_execution_id is not None or execution_token is not None


@router.get(
    "/{todo_id}/source",
    response_model=Envelope[TodoSourceResponse],
)
@envelope_errors
async def get_todo_source_for_execution(
    todo_id: str,
    request: Request,
    provided_execution_header: OptionalExecutionToken = None,
    todo_execution_id: str | None = Query(default=None, min_length=1, max_length=64),
    viewer_author_type: str | None = Query(default=None, max_length=32),
    viewer_author_id: str | None = Query(
        default=None, max_length=MAX_BOT_ID_LENGTH
    ),
    service: TodoArtifactQueryServiceProtocol = Injected(
        TodoArtifactQueryServiceProtocol
    ),
    auth_plugin: AuthPlugin = Injected(AuthPlugin),
    bot_repository: BotRepository = Injected(BotRepository),
    todo_repository: TodoRepositoryProtocol = Injected(TodoRepositoryProtocol),
    space_access: SpaceAccessServiceProtocol = Injected(SpaceAccessServiceProtocol),
) -> Envelope[TodoSourceResponse]:
    """Read source metadata using an execution credential or BOT viewer."""
    if _execution_read_requested(
        todo_execution_id=todo_execution_id,
        execution_token=provided_execution_header,
    ):
        if not todo_execution_id or not provided_execution_header:
            raise HTTPException(
                status_code=422,
                detail=(
                    "todo_execution_id and X-Todo-Execution-Token are both required"
                ),
            )
        source = await service.get_source_for_execution(
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=provided_execution_header,
        )
    elif viewer_author_type is not None or viewer_author_id is not None:
        actor_id = await _resolve_artifact_actor(
            request=request,
            todo_id=todo_id,
            user_id=None,
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
            auth_plugin=auth_plugin,
            bot_repository=bot_repository,
            todo_repository=todo_repository,
            space_access=space_access,
        )
        source = await service.get_source(
            todo_id=todo_id,
            actor_id=actor_id,
        )
    else:
        raise HTTPException(
            status_code=422,
            detail=("todo_execution_id and X-Todo-Execution-Token are both required"),
        )
    return envelope(TodoSourceResponse.from_record(source), request)


@router.get(
    "/{todo_id}/artifacts",
    response_model=Envelope[list[TodoArtifactRecordResponse]],
)
@envelope_errors
async def list_todo_artifacts(
    todo_id: str,
    request: Request,
    provided_execution_header: OptionalExecutionToken = None,
    todo_execution_id: str | None = Query(default=None, min_length=1, max_length=64),
    user_id: str | None = Query(default=None, min_length=1),
    viewer_author_type: str | None = Query(default=None, max_length=32),
    viewer_author_id: str | None = Query(
        default=None, max_length=MAX_BOT_ID_LENGTH
    ),
    include_history: bool = Query(default=False),
    service: TodoArtifactQueryServiceProtocol = Injected(
        TodoArtifactQueryServiceProtocol
    ),
    auth_plugin: AuthPlugin = Injected(AuthPlugin),
    bot_repository: BotRepository = Injected(BotRepository),
    todo_repository: TodoRepositoryProtocol = Injected(TodoRepositoryProtocol),
    space_access: SpaceAccessServiceProtocol = Injected(SpaceAccessServiceProtocol),
) -> Envelope[list[TodoArtifactRecordResponse]]:
    """List artifacts using an execution credential or browser login."""
    if _execution_read_requested(
        todo_execution_id=todo_execution_id,
        execution_token=provided_execution_header,
    ):
        if not todo_execution_id or not provided_execution_header:
            raise HTTPException(
                status_code=422,
                detail=(
                    "todo_execution_id and X-Todo-Execution-Token are both required"
                ),
            )
        records = await service.list_artifacts_for_execution(
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=provided_execution_header,
            include_history=include_history,
        )
    else:
        actor_id = await _resolve_artifact_actor(
            request=request,
            todo_id=todo_id,
            user_id=user_id,
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
            auth_plugin=auth_plugin,
            bot_repository=bot_repository,
            todo_repository=todo_repository,
            space_access=space_access,
        )
        records = await service.list_artifacts(
            todo_id=todo_id,
            actor_id=actor_id,
            include_history=include_history,
        )
    return envelope(
        [TodoArtifactRecordResponse.from_record(record) for record in records],
        request,
    )


@router.get("/{todo_id}/artifacts/{artifact_id}/content")
@envelope_errors
async def read_todo_artifact_content(
    todo_id: str,
    artifact_id: str,
    request: Request,
    provided_execution_header: OptionalExecutionToken = None,
    todo_execution_id: str | None = Query(default=None, min_length=1, max_length=64),
    user_id: str | None = Query(default=None, min_length=1),
    viewer_author_type: str | None = Query(default=None, max_length=32),
    viewer_author_id: str | None = Query(
        default=None, max_length=MAX_BOT_ID_LENGTH
    ),
    disposition: Literal["inline", "attachment"] = Query(default="attachment"),
    service: TodoArtifactQueryServiceProtocol = Injected(
        TodoArtifactQueryServiceProtocol
    ),
    auth_plugin: AuthPlugin = Injected(AuthPlugin),
    bot_repository: BotRepository = Injected(BotRepository),
    todo_repository: TodoRepositoryProtocol = Injected(TodoRepositoryProtocol),
    space_access: SpaceAccessServiceProtocol = Injected(SpaceAccessServiceProtocol),
) -> Response:
    """Read file bytes using an execution credential or browser login."""
    if _execution_read_requested(
        todo_execution_id=todo_execution_id,
        execution_token=provided_execution_header,
    ):
        if not todo_execution_id or not provided_execution_header:
            raise HTTPException(
                status_code=422,
                detail=(
                    "todo_execution_id and X-Todo-Execution-Token are both required"
                ),
            )
        download = await service.read_file_for_execution(
            todo_id=todo_id,
            artifact_id=artifact_id,
            todo_execution_id=todo_execution_id,
            execution_token=provided_execution_header,
        )
    else:
        actor_id = await _resolve_artifact_actor(
            request=request,
            todo_id=todo_id,
            user_id=user_id,
            viewer_author_type=viewer_author_type,
            viewer_author_id=viewer_author_id,
            auth_plugin=auth_plugin,
            bot_repository=bot_repository,
            todo_repository=todo_repository,
            space_access=space_access,
        )
        download = await service.read_file(
            todo_id=todo_id,
            artifact_id=artifact_id,
            actor_id=actor_id,
        )
    content = download.record.content
    file_name = str(content.get("file_name") or "artifact.bin")
    file_type = str(content.get("file_type") or "application/octet-stream")
    return Response(
        content=download.payload,
        media_type=file_type,
        headers={
            "Content-Disposition": (
                f"{disposition}; filename*=UTF-8''{quote(file_name)}"
            ),
            "Content-Length": str(len(download.payload)),
        },
    )


@router.post("/{todo_id}/report", response_model=Envelope[TodoArtifactRecordResponse])
@envelope_errors
async def report_todo_artifact(
    todo_id: str,
    body: ReportTodoArtifactRequest,
    request: Request,
    execution_token: ExecutionToken,
    service: TodoArtifactServiceProtocol = Injected(TodoArtifactServiceProtocol),
) -> Envelope[TodoArtifactRecordResponse]:
    """Persist one non-file artifact reported by the active Todo Bot run."""
    record = await run_in_threadpool(
        service.report_artifact,
        todo_id=todo_id,
        todo_execution_id=body.todo_execution_id,
        execution_token=execution_token,
        artifact_name=body.artifact_name,
        artifact_kind=body.kind,
        content=body.content,
        is_final_artifact=body.is_final_artifact,
    )
    return envelope(TodoArtifactRecordResponse.from_record(record), request)


@router.post("/{todo_id}/complete", response_model=Envelope[CompleteTodoResponse])
@envelope_errors
async def complete_todo_execution(
    todo_id: str,
    body: CompleteTodoRequest,
    request: Request,
    execution_token: ExecutionToken,
    service: TodoArtifactServiceProtocol = Injected(TodoArtifactServiceProtocol),
) -> Envelope[CompleteTodoResponse]:
    """Mark the active Bot execution complete in its collaboration Context."""
    await run_in_threadpool(
        service.report_completion,
        todo_id=todo_id,
        todo_execution_id=body.todo_execution_id,
        execution_token=execution_token,
        summary=body.summary,
        result=body.result,
    )
    return envelope(
        CompleteTodoResponse(
            todo_id=todo_id,
            todo_execution_id=body.todo_execution_id,
        ),
        request,
    )


@router.post(
    "/{todo_id}/artifacts/object-file",
    response_model=Envelope[TodoArtifactRecordResponse],
)
@envelope_errors
async def upload_todo_artifact_file(
    todo_id: str,
    request: Request,
    execution_token: ExecutionToken,
    todo_execution_id: str | None = Form(default=None, min_length=1, max_length=64),
    execution_id: str | None = Form(default=None, min_length=1, max_length=64),
    collab_context_id: str | None = Form(
        default=None,
        min_length=1,
        max_length=256,
        description="Deprecated and ignored.",
    ),
    artifact_name: str | None = Form(default=None, max_length=256),
    is_final_artifact: bool = Form(default=False),
    file: UploadFile = File(...),
    service: TodoArtifactServiceProtocol = Injected(TodoArtifactServiceProtocol),
) -> Envelope[TodoArtifactRecordResponse]:
    """Store file bytes in the shared Task object store, then persist the Todo row."""
    resolved_execution_id = _resolve_todo_execution_id(
        todo_execution_id=todo_execution_id,
        execution_id=execution_id,
    )
    payload = await file.read()
    record = await run_in_threadpool(
        _store_todo_artifact_file,
        service,
        todo_id=todo_id,
        todo_execution_id=resolved_execution_id,
        execution_token=execution_token,
        artifact_name=artifact_name,
        file_name=file.filename or "artifact.bin",
        content_type=file.content_type,
        payload=payload,
        is_final_artifact=is_final_artifact,
    )
    return envelope(TodoArtifactRecordResponse.from_record(record), request)


__all__ = ["router"]
