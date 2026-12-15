"""Wire types for the Session plugin boundary.

`Session` / `Message` are the read models the plugin returns; `Session*Request`
classes are the inputs every Session Protocol method accepts. These classes live
here (not in `api.session`, which has been removed) so engine implementations
and HTTP routers share one authoritative definition — see the `SessionService`
Protocol in `engine.community.core.session.protocol` for how they compose.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel


class Session(BaseModel):
    id: str
    key: str
    agent_id: str | None = None
    user_id: str
    title: str | None = None
    status: Literal["active", "archived", "closed"] = "active"
    created_at: datetime
    updated_at: datetime
    last_message_at: datetime | None = None
    model: str | None = None
    runtime: str | None = None
    # 工作目录（aicoding 引擎使用；openclaw 引擎不暴露此概念，保持 None）。
    # source-of-truth 在 engine 自己（aicoding 在 relay binding.cwd），
    # OCB 后端不持久化，每次 list 实时透传。
    cwd: str | None = None
    permission_mode: str | None = None
    message_count: int = 0
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    last_message: "Message | None" = None
    # 扩展信息字典，各引擎按需填充。
    # 各引擎按需填充工作项关联字段。
    ext_info: dict[str, Any] | None = None
    # 是否仍有活跃 run（由引擎在 list 时实时透传，供批量清理等前端交互禁用）。
    has_active_run: bool = False


class Message(BaseModel):
    id: str
    session_id: str
    role: Literal["user", "assistant", "system", "tool_use", "tool_result"]
    content: str
    created_at: datetime
    metadata: dict[str, Any] | None = None
    history_meta: dict[str, Any] | None = None


SessionMatchMode = Literal["substring", "prefix", "suffix"]


class SessionListRequest(BaseModel):
    user_id: str | None = None
    agent_id: str | None = None
    session_key: str | None = None
    source: str | None = None
    status: Literal["active", "archived", "all"] = "active"
    limit: int = 20
    offset: int = 0
    # 模糊名称搜索：匹配会话标题与 session key。空字符串等价于不搜索。
    q: str | None = None
    match_mode: SessionMatchMode = "substring"


class SessionCreateRequest(BaseModel):
    title: str | None = None
    user_id: str = "default"
    agent_id: str | None = None
    model: str | None = None
    runtime: str | None = None
    cwd: str | None = None
    uuid: str | None = None
    extInfo: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None


class SessionDeleteRequest(BaseModel):
    session_id: str
    force: bool = False


class SessionBatchDeleteRequest(BaseModel):
    """Fuzzy-name bulk cleanup request.

    ``user_id`` / ``agent_id`` are the caller's own identity and form a hard
    ownership boundary: only sessions whose key carries the same user+agent may
    ever be deleted. ``dry_run`` defaults to True so a caller must explicitly
    opt in to deletion; exactly one of ``query`` / ``keys`` is normally
    supplied, and providing both intersects them.
    """

    user_id: str
    agent_id: str
    query: str | None = None
    match_mode: SessionMatchMode = "substring"
    keys: list[str] | None = None
    dry_run: bool = True
    max_deletes: int = 100


class SessionClearRequest(BaseModel):
    session_id: str
    keep_system: bool = False


class SessionUpdateRequest(BaseModel):
    session_id: str
    title: str | None = None
    model: str | None = None
    runtime: str | None = None
    cwd: str | None = None
    user_id: str | None = None
    agent_id: str | None = None
    permission_mode: str | None = None
    # 引擎特定的扩展字段（驼峰命名，透传给各引擎实现）。OSS 层不定义具体
    # 内部词汇，由 corp 引擎自行解析（例如 aicoding 从中提取工作项/PR 关联）。
    ext_info: dict[str, Any] | None = None


class SessionHistoryRequest(BaseModel):
    session_id: str
    limit: int | None = None
    offset: int = 0


class SessionResetRequest(BaseModel):
    """Inputs for SessionService.reset — matches OpenClaw's sessions.reset RPC."""

    session_key: str


class SessionHistoryResult(BaseModel):
    messages: list[Message]
    total: int | None = None


class SessionResetResult(BaseModel):
    """Outcome of SessionService.reset.

    `ok=True`: the plugin reached its engine; `payload` carries the engine-
    specific success body the server relays to the frontend.

    `ok=False`: the plugin could not carry out the reset; `error_code` /
    `error_message` describe the failure in the same vocabulary as the inbound
    wire error shape. Kept as primitive fields to avoid dragging `ErrorShape`
    (a dataclass from kernel/frames.py) into this pydantic module.
    """

    ok: bool
    payload: dict[str, Any] = {}
    error_code: str | None = None
    error_message: str | None = None


__all__ = [
    "Session",
    "Message",
    "SessionMatchMode",
    "SessionListRequest",
    "SessionCreateRequest",
    "SessionDeleteRequest",
    "SessionBatchDeleteRequest",
    "SessionClearRequest",
    "SessionUpdateRequest",
    "SessionHistoryRequest",
    "SessionHistoryResult",
    "SessionResetRequest",
    "SessionResetResult",
]
