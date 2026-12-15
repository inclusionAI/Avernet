"""
Engine-agnostic standalone session router.

Uses EngineManager for default engine, falls back to factory for explicit engine param.
"""
from __future__ import annotations

import json
import asyncio
import logging
from datetime import datetime
from typing import Dict, Literal, Optional

from fastapi import APIRouter, HTTPException

from engine.community.api.caps import check_capability
from engine.community.api.response import ApiResponse
from engine.community.api.session.schemas import BatchDeleteSessionsBody, CreateSessionBody
from engine.community.core.engine.capability import Capability
from engine.community.core.session.models import (
    SessionClearRequest,
    SessionBatchDeleteRequest,
    SessionCreateRequest,
    SessionDeleteRequest,
    SessionHistoryRequest,
    SessionListRequest,
    SessionUpdateRequest,
)
from engine.community.core.aicoding.workspace_service import WorkspaceService
from engine.community.core.session_favorite import get_session_favorite_repository
from engine.community.shared.utils import (
    decode_session_key,
    managed_session_keys_equal,
)

log = logging.getLogger("web-sessions")

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


def _get_session_api(engine: Optional[str] = None):
    """Return the SessionService for the given engine."""
    log.info(f"[new-arch] _get_session_api called, engine={engine}")
    from engine.community.manager import EngineManager
    manager = EngineManager.get_instance()

    if engine is not None and engine != manager.engine:
        raise ValueError(
            f"Unsupported engine type: {engine}. Only '{manager.engine}' is supported."
        )
    return manager.session


def _validated_cwd(cwd: Optional[str]) -> Optional[str]:
    """Canonicalise a caller-supplied ``cwd`` and hold it to the allowed roots.

    ``cwd`` reaches the ``claude_code`` relay as the directory a session is bound
    to, and that session runs with ``permissionMode: bypassPermissions``. The
    relay's own ``validateDirPath`` only asks whether the path is absolute and
    is an existing directory — ``/etc`` satisfies both — so without this gate a
    caller of the create/update routes could bind the agent anywhere on the
    device it can read. Every other caller-supplied ``cwd`` on this engine is
    already held to ``AICODING_CWD_ALLOW_ROOTS`` /
    ``CONTAINER_WORKSPACE_BASE``; these two routes are brought under the same
    rule rather than being given a weaker one.

    Prefix-and-format only (:meth:`_validate_cwd_prefix`), not
    :meth:`validate_cwd`: existence is the relay's to enforce at bind time, and
    requiring it here would reject a directory the engine process cannot stat
    but the relay can. ``ValueError`` is the caller's error — the routes turn it
    into a 400 *before* their ``except Exception`` can bury it as a 500.
    """
    if not cwd:
        return cwd
    return WorkspaceService._validate_cwd_prefix(cwd)


def _fmt_dt(dt) -> str:
    if isinstance(dt, datetime):
        return dt.isoformat()
    return str(dt) if dt else ""


def _sanitize_surrogates(obj):
    # Pydantic's JSON serializer rejects unpaired UTF-16 surrogates (e.g. a
    # truncated emoji \ud83d) that can sneak in from upstream payloads, even
    # though json.loads accepts them. Round-trip through surrogatepass/replace
    # to drop the bad halves before serialization.
    if isinstance(obj, str):
        return obj.encode("utf-8", errors="surrogatepass").decode("utf-8", errors="replace")
    if isinstance(obj, dict):
        return {k: _sanitize_surrogates(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_surrogates(item) for item in obj]
    return obj


def _build_message_dict(msg) -> Dict:
    result = {
        "id": msg.id,
        "session_id": msg.session_id,
        "role": msg.role,
        "content": msg.content,
        "metadata": msg.metadata or {},
        "gmt_created": _fmt_dt(msg.created_at),
    }
    if msg.history_meta:
        result["history_meta"] = msg.history_meta
    return result


def _session_to_dict(session) -> Dict:
    result = {
        "id": session.id,
        "title": session.title or session.id,
        "user_id": session.user_id,
        "agent_id": session.agent_id,
        "model": session.model,
        "permission_mode": session.permission_mode,
        "cwd": session.cwd,
        "gmt_created": _fmt_dt(session.created_at),
        "gmt_modified": _fmt_dt(session.updated_at),
        "message_count": session.message_count,
    }
    if session.runtime:
        result["runtime"] = session.runtime
    if session.last_message:
        result["last_message"] = _build_message_dict(session.last_message)
    if session.ext_info:
        result["ext_info"] = session.ext_info
    # NOTE: engine-specific, additive fields (e.g. ``has_active_run``) must not
    # leak into this shared serializer: it also backs /api/session-favorites and
    # /api/aicoding/sessions, whose response contracts are frozen. Read them
    # defensively where they are actually needed (or in the dedicated router).
    return _sanitize_surrogates(result)


def _message_to_dict(msg) -> Dict:
    return _sanitize_surrogates(_build_message_dict(msg))


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("")
async def list_sessions(
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    session_key: str | None = None,
    source: str | None = None,
    q: str | None = None,
    match_mode: Literal["substring", "prefix", "suffix"] = "substring",
    limit: int = 20,
    offset: int = 0,
    engine: Optional[str] = None,
) -> ApiResponse:
    log.info(
        f"[list_sessions] 收到请求: user_id={user_id}, agent_id={agent_id}, "
        f"has_query={bool(q and q.strip())}, match_mode={match_mode}, "
        f"limit={limit}, offset={offset}, engine={engine}"
    )
    warning = check_capability(Capability.SESSION_LIST)
    try:
        api = _get_session_api(engine)
        sessions = await api.list(SessionListRequest(
            user_id=user_id,
            agent_id=agent_id,
            session_key=session_key,
            source=source,
            limit=limit,
            offset=offset,
            q=q,
            match_mode=match_mode,
        ))
        log.info(f"[list_sessions] 查询完成, 返回 {len(sessions)} 条会话")
        data = [_session_to_dict(s) for s in sessions]
        # Fuzzy-name search is the bulk-cleanup preview path and needs to know
        # which hits are still running. Expose the flag only on this new query
        # path, and only when the engine actually provides it — the shared
        # serializer (and therefore /api/session-favorites) stays untouched.
        if q and q.strip():
            for item, session in zip(data, sessions):
                has_active_run = getattr(session, "has_active_run", None)
                if has_active_run is not None:
                    item["has_active_run"] = bool(has_active_run)
        return ApiResponse(
            success=True,
            data=data,
            warning=warning,
        )
    except (ConnectionError, TimeoutError) as e:
        log.error(f"[list_sessions] gateway unavailable: {e}", exc_info=True)
        raise HTTPException(status_code=503, detail="Session gateway unavailable") from e
    except Exception as e:
        log.error(f"[list_sessions] 执行异常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("")
async def create_session(body: CreateSessionBody) -> ApiResponse:
    warning = check_capability(Capability.SESSION_CREATE)
    # Outside the try: this route's ``except Exception`` maps everything to 500,
    # which would turn a rejected cwd into a server error instead of a 400.
    try:
        cwd = _validated_cwd(body.cwd)
    except ValueError as e:
        log.warning("[create_session] cwd 拒绝: %s", e)
        raise HTTPException(status_code=400, detail=str(e)) from e
    try:
        api = _get_session_api(body.engine)
        log.info(f"[create_session] 收到请求: title={body.title}, user_id={body.user_id}, agent_id={body.agent_id}, model={body.model}, runtime={body.runtime}, cwd={body.cwd}, engine={body.engine}, uuid={body.uuid}")
        session = await api.create(SessionCreateRequest(
            title=body.title, user_id=body.user_id or "default", agent_id=body.agent_id, model=body.model,
            runtime=body.runtime,
            cwd=cwd,
            uuid=body.uuid,
            extInfo=body.extInfo,
            payload=body.payload,
        ))
        log.info(f"[create_session] 创建成功: session_id={session.id}")
        return ApiResponse(success=True, data=_session_to_dict(session), warning=warning)
    except Exception as e:
        log.error(f"[create_session] 执行异常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/batch-delete")
async def batch_delete_sessions(body: BatchDeleteSessionsBody) -> ApiResponse:
    """按标题 / session key 的模糊名称模式预览或执行批量清理。"""
    warning = check_capability(Capability.SESSION_DELETE)
    has_query = bool(body.query and body.query.strip())
    has_keys = bool(body.keys)
    # Ownership boundary: a bulk delete is only ever allowed inside the
    # caller's own user+agent scope. Missing scope is a hard 400 — never fall
    # back to an unscoped sweep.
    user_id = (body.user_id or "").strip()
    agent_id = (body.agent_id or "").strip()
    if not user_id:
        raise HTTPException(
            status_code=400, detail="user_id is required for batch delete"
        )
    if not agent_id:
        raise HTTPException(
            status_code=400, detail="agent_id is required for batch delete"
        )
    # Fail closed on a non-boolean dry_run: a string like "false" must never be
    # coerced into an executable delete.
    if not isinstance(body.dry_run, bool):
        raise HTTPException(
            status_code=400, detail="dry_run must be a boolean"
        )
    if not has_query and not has_keys:
        raise HTTPException(
            status_code=400, detail="query or keys is required for batch delete"
        )
    if body.max_deletes <= 0 or body.max_deletes > 1000:
        raise HTTPException(
            status_code=400, detail="max_deletes must be between 1 and 1000"
        )
    try:
        api = _get_session_api(body.engine)
        batch_delete = getattr(api, "batch_delete", None)
        if batch_delete is None:
            raise NotImplementedError("session engine has no batch_delete")
        result = await batch_delete(SessionBatchDeleteRequest(
            user_id=user_id,
            agent_id=agent_id,
            query=body.query,
            match_mode=body.match_mode,
            keys=body.keys,
            dry_run=body.dry_run,
            max_deletes=body.max_deletes,
        ))
        if not isinstance(result, dict):
            raise NotImplementedError("session engine has no batch_delete")
        log.info(
            "[batch_delete_sessions] dry_run=%s scanned=%s matched=%s deleted=%s",
            result.get("dryRun"),
            result.get("scanned"),
            result.get("matched"),
            result.get("deleted"),
        )
        return ApiResponse(success=True, data=result, warning=warning)
    except NotImplementedError as e:
        raise HTTPException(
            status_code=501, detail="Session engine does not support bulk cleanup"
        ) from e
    except HTTPException:
        raise
    except (ConnectionError, TimeoutError) as e:
        log.error(f"[batch_delete_sessions] gateway unavailable: {e}", exc_info=True)
        raise HTTPException(status_code=503, detail="Session gateway unavailable") from e
    except Exception as e:
        log.error(f"[batch_delete_sessions] 执行异常: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{session_id}")
async def get_session(session_id: str, engine: Optional[str] = None) -> ApiResponse:
    log.info(f"[get_session] 收到请求: session_id={session_id}, engine={engine}")
    # Uses the underlying list() plugin method to find one session; SESSION_LIST
    # is the matching capability. The plugin filters a session_key before
    # pagination, so an inactive conversation cannot be mistaken for missing
    # merely because it falls outside the first page.
    warning = check_capability(Capability.SESSION_LIST)
    decoded_id = decode_session_key(session_id)
    if decoded_id != session_id:
        log.info(f"[get_session] session_id 解码: {session_id} -> {decoded_id}")
    session_id = decoded_id
    try:
        api = _get_session_api(engine)
        # Engines that support exact lookup filter before pagination. Engines that
        # do not yet support it retain the previous first-100 fallback behavior.
        sessions = await api.list(
            SessionListRequest(session_key=session_id, limit=100, offset=0)
        )
        log.info(f"[get_session] 列表查询返回 {len(sessions)} 条, 正在匹配 session_id={session_id}")
        session = next(
            (
                s
                for s in sessions
                if managed_session_keys_equal(s.id, session_id)
            ),
            None,
        )
        if not session:
            log.warning(f"[get_session] 未找到会话: session_id={session_id}")
            raise HTTPException(status_code=404, detail="Session not found")
        log.info(f"[get_session] 找到会话: session_id={session.id}, title={session.title}")
        return ApiResponse(success=True, data=_session_to_dict(session), warning=warning)
    except HTTPException:
        raise
    except (ConnectionError, TimeoutError) as error:
        log.error(f"[get_session] gateway unavailable: {error}", exc_info=True)
        raise HTTPException(status_code=503, detail="Session gateway unavailable") from error
    except Exception as e:
        log.error(f"[get_session] 执行异常: session_id={session_id}, error={e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{session_id}")
async def delete_session(session_id: str, force: bool = False, engine: Optional[str] = None) -> ApiResponse:
    log.info(f"[delete_session] 收到请求: session_id={session_id}, force={force}, engine={engine}")
    warning = check_capability(Capability.SESSION_DELETE)
    session_id = decode_session_key(session_id)
    try:
        api = _get_session_api(engine)
        ok = await api.delete(SessionDeleteRequest(session_id=session_id, force=force))
        if not ok:
            # The plugin ``delete`` contract returns ``False`` both for a
            # missing session and for an operational failure (connection
            # error, gateway error). One ambiguous 404 makes the caller's
            # idempotent re-delete of an already-removed session fail and
            # floods online ERROR alerts with retryable noise, while a
            # genuine delete failure stays indistinguishable. Re-list to
            # resolve the two cases, mirroring get_session: a session that is
            # already gone is an unambiguous 404 the backend treats as
            # idempotent success; a session that still exists means the
            # engine failed to delete it and that failure must surface as 5xx.
            # If the existence probe itself raises, absence is NOT confirmed —
            # keep the legacy ambiguous 404 so the backend preserves the
            # retryable ownership record instead of trusting an unverified
            # empty answer.
            try:
                sessions = await api.list(
                    SessionListRequest(session_key=session_id, limit=100, offset=0)
                )
            except Exception as probe_error:
                log.error(
                    f"[delete_session] 删除失败且存在性复核异常, 保留歧义语义: "
                    f"session_id={session_id}, error={probe_error}"
                )
                raise HTTPException(
                    status_code=404, detail="Session not found or delete failed"
                )
            still_exists = any(
                managed_session_keys_equal(s.id, session_id) for s in sessions
            )
            if still_exists:
                log.error(f"[delete_session] 删除失败, 会话仍存在: session_id={session_id}")
                raise HTTPException(status_code=500, detail="Session delete failed")
            log.warning(f"[delete_session] 会话不存在, 视为已删除: session_id={session_id}")
            raise HTTPException(status_code=404, detail="Session not found")
        try:
            await asyncio.to_thread(get_session_favorite_repository().remove_session, session_id)
        except Exception as cleanup_error:
            # The engine has already deleted the session. Do not misreport that
            # successful destructive operation because local metadata cleanup failed.
            log.warning(
                "[delete_session] 收藏记录清理失败: session_id=%s, error=%s",
                session_id,
                cleanup_error,
            )
        log.info(f"[delete_session] 删除成功: session_id={session_id}")
        return ApiResponse(success=True, message="Session deleted", warning=warning)
    except HTTPException:
        raise
    except Exception as e:
        log.error(f"[delete_session] 执行异常: session_id={session_id}, error={e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/{session_id}/messages")
async def get_session_messages(
    session_id: str,
    limit: Optional[int] = None,
    offset: int = 0,
    engine: Optional[str] = None,
) -> ApiResponse:
    log.info(f"[get_session_messages] 收到请求: session_id={session_id}, limit={limit}, offset={offset}, engine={engine}")
    warning = check_capability(Capability.SESSION_HISTORY)
    session_id = decode_session_key(session_id)
    try:
        api = _get_session_api(engine)
        result = await api.get_history(SessionHistoryRequest(
            session_id=session_id, limit=limit, offset=offset,
        ))
        log.info(f"[get_session_messages] 查询完成: session_id={session_id}, 返回 {len(result.messages)} 条消息")
        return ApiResponse(
            success=True,
            data=[_message_to_dict(m) for m in result.messages],
            total=result.total,
            warning=warning,
        )
    except Exception as e:
        log.error(f"[get_session_messages] 执行异常: session_id={session_id}, error={e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/{session_id}/messages")
async def clear_session_messages(session_id: str, engine: Optional[str] = None) -> ApiResponse:
    log.info(f"[clear_session_messages] 收到请求: session_id={session_id}, engine={engine}")
    # Clearing the message history is a destructive session write — gate on
    # SESSION_DELETE since there's no dedicated "clear messages" capability.
    warning = check_capability(Capability.SESSION_DELETE)
    session_id = decode_session_key(session_id)
    try:
        api = _get_session_api(engine)
        await api.clear(SessionClearRequest(session_id=session_id))
        log.info(f"[clear_session_messages] 清除成功: session_id={session_id}")
        return ApiResponse(success=True, message="Messages cleared", warning=warning)
    except Exception as e:
        log.error(f"[clear_session_messages] 执行异常: session_id={session_id}, error={e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/{session_id}/update")
async def update_session(
    session_id: str,
    title: Optional[str] = None,
    model: Optional[str] = None,
    runtime: Optional[str] = None,
    cwd: Optional[str] = None,
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    permission_mode: Optional[str] = None,
    ext_info: Optional[str] = None,
    engine: Optional[str] = None,
) -> ApiResponse:
    # ext_info 为可选 JSON 字符串，引擎实现自行解析其中命名空间化的扩展
    # 字段（OSS 层不感知具体内部词汇）。
    parsed_ext_info = None
    if ext_info:
        try:
            parsed_ext_info = json.loads(ext_info)
        except (json.JSONDecodeError, TypeError):
            raise HTTPException(status_code=400, detail="ext_info must be valid JSON")
    log.info(f"[update_session] 收到请求: session_id={session_id}, title={title}, model={model}, runtime={runtime}, cwd={cwd}, permission_mode={permission_mode}, engine={engine}")
    warning = check_capability(Capability.SESSION_UPDATE)
    session_id = decode_session_key(session_id)
    # Same gate as create, and for the same reason: the public create route
    # reaches this one for a friend bot, whose requested fields are applied
    # through /update rather than the create body.
    try:
        cwd = _validated_cwd(cwd)
    except ValueError as e:
        log.warning("[update_session] cwd 拒绝: %s", e)
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        api = _get_session_api(engine)
        session = await api.update(SessionUpdateRequest(
            session_id=session_id,
            title=title,
            model=model,
            runtime=runtime,
            cwd=cwd,
            user_id=user_id,
            agent_id=agent_id,
            permission_mode=permission_mode,
            ext_info=parsed_ext_info,
        ))
        log.info(f"[update_session] 更新成功: session_id={session.id}")
        return ApiResponse(success=True, data=_session_to_dict(session), warning=warning)
    except Exception as e:
        log.error(f"[update_session] 执行异常: session_id={session_id}, error={e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
