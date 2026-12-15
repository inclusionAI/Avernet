"""Session router HTTP schemas.

HTTP-only request bodies. Plugin-boundary types (`SessionListRequest`,
`SessionCreateRequest`, etc.) live in `engine.community.core.session.models` and are
imported directly by the router.
"""
from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel

from engine.community.core.session.models import SessionMatchMode


class CreateSessionBody(BaseModel):
    """创建会话请求体"""
    title: Optional[str] = None
    user_id: Optional[str] = None
    agent_id: Optional[str] = None
    model: Optional[str] = None
    runtime: Optional[str] = None
    # 工作目录：省略时由引擎自行决定默认值（claude_code 引擎在 relay 侧回落到
    # DEFAULT_CWD）。不暴露工作目录概念的引擎会忽略该字段。
    cwd: Optional[str] = None
    engine: Optional[str] = None
    uuid: Optional[str] = None
    extInfo: Optional[dict[str, Any]] = None
    payload: Optional[dict[str, Any]] = None


class UpdateSessionBody(BaseModel):
    """更新会话请求体"""
    title: Optional[str] = None
    model: Optional[str] = None
    runtime: Optional[str] = None
    cwd: Optional[str] = None
    user_id: Optional[str] = None
    agent_id: Optional[str] = None
    permission_mode: Optional[str] = None
    # 引擎特定扩展字段（OSS 层不感知具体内部词汇）。
    ext_info: Optional[dict[str, Any]] = None
    engine: Optional[str] = None


class BatchDeleteSessionsBody(BaseModel):
    """按名称模式预览 / 执行批量清理的请求体。

    ``user_id`` / ``agent_id`` 必填，且只允许删除该 user+agent 名下的会话：

    * 缺失或空白 → 400，请求被拒绝；
    * 只有 key 中能解析出同名 user 与 agent 的会话才进入候选。

    ``dry_run`` 必须是 JSON 布尔值（默认 True）：调用方必须显式传 False
    才会真正删除；字符串 / 数字 / null 等非布尔值一律 400 fail-closed，
    绝不做 truthy 强转，避免 ``"false"`` 被当成可执行删除。

    ``query`` 与 ``keys`` 至少提供一个；同时提供时取交集。
    """

    user_id: Optional[str] = None
    agent_id: Optional[str] = None
    query: Optional[str] = None
    match_mode: SessionMatchMode = "substring"
    keys: Optional[list[str]] = None
    # Any + explicit isinstance check in the router so a non-boolean value is
    # rejected with a 400 instead of being Pydantic-coerced into a bool.
    dry_run: Any = True
    max_deletes: int = 100
    engine: Optional[str] = None


__all__ = ["CreateSessionBody", "UpdateSessionBody", "BatchDeleteSessionsBody"]
