"""File-system based resource API — thin HTTP adapter over ResourceFileService.

Every file operation (list / upload / download / preview / delete / mkdir) delegates
to :class:`ResourceFileService`, which addresses files by the logical
``workspace/<rel>`` namespace and is provider-agnostic — per-provider container/host
path composition lives in the device-filesystem plugin's mapper, and the dispatcher
picks the right plugin (arca / teclaw / baas incl. desktop / local) by the bot's
binding. This adapter only shapes requests/responses and maps errors to HTTP status.

Path sandboxing: ``path`` params are relative to the bot's workspace root; directory
traversal is rejected downstream.
"""
from __future__ import annotations

import logging
from typing import List as ListType
from typing import Optional
from urllib.parse import quote

from agentclaw.community.adapters.http.dependencies import (
    RequestContext,
    get_request_context,
)
from agentclaw.community.adapters.http.resources.schemas import (
    FileActionResponse,
    FileItem,
    FileListResponse,
    FileUploadResponse,
    PreviewData,
    PreviewResponse,
)
from agentclaw.community.api.collaborator_service import CollaboratorServiceProtocol
from agentclaw.community.core.bot_collaborator.interceptor import (
    CollaboratorPermissionInterceptor,
    with_interceptors,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.addressing import BotAddressResolver
from agentclaw.community.core.bot_management.errors import (
    BotAddressNotFoundError,
    BotLookupAmbiguousError,
)
from agentclaw.community.core.bot_management.services.engine_resolver import (
    resolve_runtime_engine_for_bot,
)
from agentclaw.community.core.devices.errors import DeviceFileSystemReadOnlyError
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError, DeviceConnectionUnavailableError
from agentclaw.community.core.devices.services.device_filesystem import (
    FileTooLargeError,
)
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.publishing import (
    BotPublishRepositoryProtocol,
)
from agentclaw.community.core.resources.service import DirectoryDeleteFailed
from agentclaw.community.core.services.resource_file_service import (
    ResourceFileService,
    is_readonly,
)
from agentclaw.community.di import Injected
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/files", tags=["resource-files"])


_MIME_TYPES = {
    'pdf': 'application/pdf', 'txt': 'text/plain', 'md': 'text/markdown',
    'json': 'application/json', 'jsonl': 'text/plain', 'yaml': 'application/yaml', 'yml': 'application/yaml',
    'xml': 'application/xml', 'html': 'text/html', 'htm': 'text/html',
    'css': 'text/css', 'js': 'application/javascript', 'csv': 'text/csv',
    'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
    'gif': 'image/gif', 'svg': 'image/svg+xml', 'mp4': 'video/mp4',
    'mp3': 'audio/mpeg', 'doc': 'application/msword',
    'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'xls': 'application/vnd.ms-excel',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'zip': 'application/zip', 'tar': 'application/x-tar', 'gz': 'application/gzip',
}
_INLINE_TYPES = {'pdf', 'txt', 'md', 'json', 'jsonl', 'xml', 'html', 'png', 'jpg', 'jpeg', 'gif', 'svg', 'mp4', 'mp3'}


# ---- Helpers ----


def _resolve_params(
    ctx: RequestContext,
    bot_id: Optional[str] = None,
    engine_type: Optional[str] = None,
    owner_id: Optional[str] = None,
    *,
    bot_repo: BotRepository,
) -> tuple:
    """Resolve (effective_owner_id, effective_bot_id, engine_type) for file ops.

    ``engine_type`` defaults to the bot's ``active_engine`` (looked up by bot_id) so
    the frontend needn't pass it. ``owner_id`` (collaborator access) falls back to the
    request user. (Also imported by the sibling search/zip router.)
    """
    effective_bot_id = bot_id or ctx.bot_id or "default"
    effective_owner_id = owner_id or ctx.user_id
    engine_owner_id = effective_owner_id
    if effective_bot_id != "default":
        try:
            resolved = BotAddressResolver(bot_repo).resolve(
                bot_id=effective_bot_id, legacy_owner_id=effective_owner_id
            )
            effective_owner_id = resolved.entity_id
            engine_owner_id = resolved.current_owner_id
        except BotAddressNotFoundError:
            raise HTTPException(status_code=404, detail="Bot not found") from None
        except BotLookupAmbiguousError:
            raise HTTPException(status_code=409, detail="Ambiguous Bot address") from None
    return (
        effective_owner_id,
        effective_bot_id,
        resolve_runtime_engine_for_bot(
            bot_id=effective_bot_id,
            owner_id=engine_owner_id,
            override=engine_type,
            bot_repo=bot_repo,
        ),
    )


def _content_headers(path: str) -> tuple[str, str]:
    """(media_type, content_disposition) for a download path.

    Single caller is ``download_file``; force ``attachment`` so the browser
    always saves the file instead of rendering text/json inline in the tab.
    (``preview_file`` returns JSON via ``PreviewResponse`` and never lands here,
    so the old ``inline`` branch for browsable types is gone.)
    """
    filename = path.rsplit('/', 1)[-1] if '/' in path else path
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    media_type = _MIME_TYPES.get(ext, 'application/octet-stream')
    return media_type, f"attachment; filename*=UTF-8''{quote(filename)}"


def _authorize_preview_bot(
    *,
    bot_id: str,
    requested_owner_id: str | None,
    user_id: str,
    bot_repo: BotRepository,
    collaborator_svc: CollaboratorServiceProtocol,
) -> str:
    """Return the authoritative owner after authorizing preview access.

    ``owner_id`` is caller-controlled and therefore cannot establish ownership.
    Prefer an exact requested-owner match for existing collaborator calls, then
    resolve the bot's stored owner and authorize the authenticated user against it.
    """
    # ``default`` is a logical local/fallback bot and normally has no database row.
    # Keep that compatibility path independent of the repository, but never use a
    # different caller-supplied owner as an authorization identity.
    if bot_id == "default":
        if requested_owner_id and requested_owner_id != user_id:
            raise HTTPException(
                status_code=403,
                detail="No permission to access this bot's files",
            )
        return user_id

    addresses = BotAddressResolver(bot_repo)
    try:
        try:
            resolved = addresses.resolve(
                bot_id=bot_id, legacy_owner_id=requested_owner_id or user_id
            )
        except BotAddressNotFoundError:
            if requested_owner_id:
                # Preserve Legacy preview's explicit cross-owner refusal (403)
                # for an existing unique Bot. This lookup only selects the
                # denial status; it never authorizes or reads resource files.
                addresses.resolve(bot_id=bot_id, allow_unique_bot_id=True)
                raise HTTPException(status_code=403, detail="No permission to access this bot's files") from None
            resolved = addresses.resolve(bot_id=bot_id, allow_unique_bot_id=True)
        bot = resolved.bot
    except BotAddressNotFoundError:
        raise HTTPException(status_code=404, detail="Bot not found") from None
    except BotLookupAmbiguousError:
        raise HTTPException(status_code=409, detail="Ambiguous Bot address") from None

    authoritative_owner_id = (bot or {}).get("owner_id")
    if not isinstance(authoritative_owner_id, str) or not authoritative_owner_id:
        raise HTTPException(status_code=404, detail="Bot not found")

    if user_id == authoritative_owner_id:
        return resolved.entity_id

    try:
        permission = collaborator_svc.check_collaborator_permission(
            bot_id=bot_id,
            owner_id=authoritative_owner_id,
            user_id=user_id,
            required_level=PermissionLevel.ADMIN,
        )
    except Exception as exc:
        logger.warning(
            "[preview_file] permission check failed user_id=%s bot_id=%s: %s",
            user_id, bot_id, exc,
        )
        raise HTTPException(
            status_code=403,
            detail="No permission to access this bot's files",
        ) from exc

    if not permission.get("has_permission"):
        raise HTTPException(
            status_code=403,
            detail="No permission to access this bot's files",
        )
    return resolved.entity_id


def _validate_preview_publish(
    *,
    publish_id: str | None,
    bot_id: str,
    publish_repo: BotPublishRepositoryProtocol,
) -> None:
    """Ensure an optional publish record belongs to the authorized bot."""
    if not publish_id:
        return
    try:
        publish_record = publish_repo.get_by_id(int(publish_id))
    except (TypeError, ValueError):
        publish_record = None
    if publish_record is None or publish_record.source_bot_id != bot_id:
        raise HTTPException(
            status_code=400,
            detail=f"Failed to get device info for publish_id={publish_id}",
        )


# ---- Endpoints ----


@router.get("", response_model=FileListResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,
))
async def list_files(
    path: str = Query("", description="Relative path from workspace root"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    publish_id: Optional[str] = Query(None, description="Publish ID for reading from published bot device"),
    device_uuid: Optional[str] = Query(None, description="Device UUID for multi-instance targeting; omitted → active instance"),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    file_svc: ResourceFileService = Injected(ResourceFileService),
) -> FileListResponse:
    """List directory contents at given path (default: workspace root)."""
    eid, ebid, eeng = _resolve_params(ctx, bot_id, engine_type, owner_id, bot_repo=bot_repo)
    try:
        items = await file_svc.list_dir(
            entity_id=eid, bot_id=ebid, engine_type=eeng, path=path, publish_id=publish_id,
            device_uuid=device_uuid, checked=True,
        )
    except (DeviceOfflineError, DeviceConnectionUnavailableError) as e:
        # Same translation as ``download_file``/``preview_file``: the checked
        # seam classified the transport failure as device unavailability, so the
        # listing must answer with a retryable 503 rather than an opaque 500.
        raise HTTPException(status_code=503, detail="Device temporarily unavailable") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return FileListResponse(path=path, items=[FileItem(**i) for i in items])


@router.post("/upload", response_model=FileUploadResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
))
async def upload_files(
    files: ListType[UploadFile] = File(...),
    path: str = Query("", description="Target directory relative to workspace root"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    file_svc: ResourceFileService = Injected(ResourceFileService),
) -> FileUploadResponse:
    """Upload file(s) to specified directory."""
    if not files:
        raise HTTPException(status_code=400, detail="No files provided")

    eid, ebid, eeng = _resolve_params(ctx, bot_id, engine_type, owner_id, bot_repo=bot_repo)

    # any path separator in a filename means a directory upload (preserve structure)
    preserve = any('/' in (f.filename or '') for f in files)
    uploaded: list[FileItem] = []
    errors: list[dict] = []
    for file in files:
        try:
            result = await file_svc.upload_file(
                entity_id=eid, bot_id=ebid, engine_type=eeng,
                target_dir=path, filename=file.filename or "unnamed",
                data=await file.read(), preserve_structure=preserve,
            )
            uploaded.append(FileItem(**result))
        except ValueError as e:
            errors.append({"filename": file.filename, "error": str(e)})
        except Exception as e:
            logger.error(f"[upload_files] Failed: {file.filename}, {e}")
            errors.append({"filename": file.filename, "error": str(e)})

    return FileUploadResponse(success=len(errors) == 0, uploaded=uploaded,
                              errors=errors if errors else None)


@router.get("/download")
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,
))
async def download_file(
    path: str = Query(..., description="File relative path from workspace root"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    publish_id: Optional[str] = Query(None, description="Publish ID for reading from published bot device"),
    device_uuid: Optional[str] = Query(None, description="Device UUID for multi-instance targeting; omitted → active instance"),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    file_svc: ResourceFileService = Injected(ResourceFileService),
):
    """Download file content as a streaming response."""
    eid, ebid, eeng = _resolve_params(ctx, bot_id, engine_type, owner_id, bot_repo=bot_repo)
    try:
        content = await file_svc.read_file(
            entity_id=eid, bot_id=ebid, engine_type=eeng, path=path,
            publish_id=publish_id, device_uuid=device_uuid, enforce_download_limit=True, checked=True,
        )
    except (DeviceOfflineError, DeviceConnectionUnavailableError) as e:
        raise HTTPException(status_code=503, detail="Device temporarily unavailable") from e
    except FileTooLargeError as e:
        raise HTTPException(status_code=413, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if content is None:
        raise HTTPException(status_code=404, detail="File not found")

    media_type, content_disp = _content_headers(path)

    async def _iter():
        yield content

    return StreamingResponse(
        _iter(), media_type=media_type,
        headers={'Content-Disposition': content_disp, 'Content-Length': str(len(content))},
    )


@router.get("/preview", response_model=PreviewResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
    persist_audit_log=False,
))
async def preview_file(
    path: str = Query(..., description="File relative path from workspace root"),
    max_size: int = Query(1024 * 1024, description="Max preview size in bytes"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    publish_id: Optional[str] = Query(None, description="Publish ID for reading from published bot device"),
    device_uuid: Optional[str] = Query(None, description="Device UUID for multi-instance targeting; omitted → active instance"),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    collaborator_svc: CollaboratorServiceProtocol = Injected(CollaboratorServiceProtocol),
    publish_repo: BotPublishRepositoryProtocol = Injected(BotPublishRepositoryProtocol),
    file_svc: ResourceFileService = Injected(ResourceFileService),
) -> PreviewResponse:
    """Preview file content (text files only)."""
    ebid = bot_id or ctx.bot_id or "default"
    eid = _authorize_preview_bot(
        bot_id=ebid,
        requested_owner_id=owner_id,
        user_id=ctx.user_id,
        bot_repo=bot_repo,
        collaborator_svc=collaborator_svc,
    )
    eid, ebid, eeng = _resolve_params(ctx, ebid, engine_type, eid, bot_repo=bot_repo)
    _validate_preview_publish(
        publish_id=publish_id,
        bot_id=ebid,
        publish_repo=publish_repo,
    )
    try:
        content = await file_svc.read_file(
            entity_id=eid, bot_id=ebid, engine_type=eeng, path=path,
            publish_id=publish_id, device_uuid=device_uuid, checked=True,
        )
    except (DeviceOfflineError, DeviceConnectionUnavailableError) as e:
        raise HTTPException(status_code=503, detail="Device temporarily unavailable") from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if content is None:
        raise HTTPException(status_code=404, detail="File not found")
    if len(content) > max_size:
        raise HTTPException(status_code=413, detail=f"File too large for preview (max {max_size} bytes)")
    return PreviewResponse(
        success=True,
        data=PreviewData(content=content.decode('utf-8', errors='replace'), size=len(content)),
    )


@router.delete("", response_model=FileActionResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
))
async def delete_file(
    path: str = Query(..., description="File/dir relative path from workspace root"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    file_svc: ResourceFileService = Injected(ResourceFileService),
) -> FileActionResponse:
    """Delete a file or directory."""
    if is_readonly(path):
        raise HTTPException(status_code=403, detail="Cannot delete read-only file")

    eid, ebid, eeng = _resolve_params(ctx, bot_id, engine_type, owner_id, bot_repo=bot_repo)
    try:
        ok = await file_svc.delete(
            entity_id=eid, bot_id=ebid, engine_type=eeng, path=path,
            report_directory_failure=True,
        )
    except DirectoryDeleteFailed as exc:
        raise HTTPException(status_code=502, detail="Delete storage failed") from exc
    except (DeviceOfflineError, DeviceConnectionUnavailableError) as exc:
        # The device layer classified a 5xx/transport fault as temporary
        # unavailability (see BaasDeviceFileSystem.delete_tree/delete_file) —
        # the same retryable 503 ``list_files``/``download_file`` answer, NOT the
        # ``[Public 502] ... Delete storage failed`` defect sample the bare
        # DirectoryDeleteFailed branch bears. "Delete storage failed" stays for
        # a confirmed device *refusal*; a transient upstream fault is a retry.
        raise HTTPException(status_code=503, detail="Device temporarily unavailable") from exc
    if not ok:
        raise HTTPException(status_code=404, detail="File not found")
    return FileActionResponse(success=True, message="Deleted")


@router.post("/mkdir", response_model=FileActionResponse)
@with_interceptors(CollaboratorPermissionInterceptor(
    bot_id="$bot_id",
    owner_id="$owner_id",
))
async def create_directory(
    path: str = Form(..., description="Directory relative path from workspace root"),
    bot_id: Optional[str] = Query(None, description="Bot ID"),
    engine_type: Optional[str] = Query(None, description="Engine override; defaults to bot's active_engine"),
    owner_id: Optional[str] = Query(None, description="Bot owner ID. Required for collaborators."),
    ctx: RequestContext = Depends(get_request_context),
    bot_repo: BotRepository = Injected(BotRepository),
    file_svc: ResourceFileService = Injected(ResourceFileService),
) -> FileActionResponse:
    """Create a new directory."""
    eid, ebid, eeng = _resolve_params(ctx, bot_id, engine_type, owner_id, bot_repo=bot_repo)
    try:
        await file_svc.create_directory(entity_id=eid, bot_id=ebid, engine_type=eeng, path=path)
    except DeviceFileSystemReadOnlyError:
        raise HTTPException(status_code=403, detail={"code": "filesystem_read_only"})
    except Exception as e:
        logger.error(f"[create_directory] Failed: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to create directory: {str(e)}")
    return FileActionResponse(success=True, message=f"Directory created: {path}")
