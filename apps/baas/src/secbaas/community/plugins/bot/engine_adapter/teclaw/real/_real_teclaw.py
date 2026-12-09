"""TeClaw 引擎 adapter。

薄封装:``ws_path`` 命中 engine 侧 teclaw 专属 router ``/api/teclaw/ws``;
``session_consistency_key`` 返回 teclaw 专属亲和键
``agent:main:default:{run_id}:user:{user_id}``;``create_adapter_session``
不需要解析裸 key,先 ``get_session`` 探测 planned_id(sessionKey)是否存在,
存在复用,不存在以该 id 创建新会话。
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp

from secbaas.community.api.bot_runtime import BotRateLimitError
from secbaas.community.logger import get_logger

from ..._base import BaseEngineAdapter

logger = get_logger("core-bot-run")

_TECLAW_SESSION_RATE_LIMIT_CODES: frozenset[str] = frozenset(
    {
        "ACTIVE_SESSION_LIMIT_EXCEEDED",
        "ACTIVE_SESSION_RATE_LIMIT_UNAVAILABLE",
    }
)


def _parse_retryable(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"false", "0", "no"}:
            return False
        if lowered in {"true", "1", "yes"}:
            return True
    return bool(value)


def _parse_retry_after_seconds(headers: Any, retry_after_ms: int | None) -> int | None:
    if headers is not None:
        raw_header = headers.get("Retry-After")
        if raw_header is not None:
            raw_str = str(raw_header).strip()
            try:
                parsed = int(raw_str)
                if parsed >= 0:
                    return parsed
            except (TypeError, ValueError):
                try:
                    dt = parsedate_to_datetime(raw_str)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=UTC)
                    delta = (dt - datetime.now(UTC)).total_seconds()
                    return max(0, math.ceil(delta))
                except (TypeError, ValueError):
                    pass
    if isinstance(retry_after_ms, (int, float)) and retry_after_ms > 0:
        return max(1, math.ceil(retry_after_ms / 1000))
    return None


def _translate_teclaw_session_error(
    exc: aiohttp.ClientResponseError,
) -> BotRateLimitError | None:
    """Translate TEClaw POST /api/v1/sessions 429/503 rate-limit errors."""
    body = getattr(exc, "response_body", None)
    body_dict = body if isinstance(body, dict) else {}
    error_obj = body_dict.get("error")
    error_dict = error_obj if isinstance(error_obj, dict) else {}
    error_code = error_dict.get("code")
    if not isinstance(error_code, str) or not error_code.strip():
        error_code = None

    is_rate_limit = exc.status == 429 or (
        exc.status == 503 and error_code in _TECLAW_SESSION_RATE_LIMIT_CODES
    )
    if not is_rate_limit:
        return None

    message = (
        error_dict.get("message")
        if isinstance(error_dict.get("message"), str) and error_dict.get("message")
        else body_dict.get("detail")
        if isinstance(body_dict.get("detail"), str) and body_dict.get("detail")
        else exc.message or "TEClaw active session rate limit exceeded"
    )
    details = (
        error_dict.get("details")
        if isinstance(error_dict.get("details"), dict)
        else None
    )
    retryable = _parse_retryable(error_dict.get("retryable"), default=True)
    raw_retry_ms = error_dict.get("retryAfterMs")
    retry_after_ms = (
        int(raw_retry_ms)
        if isinstance(raw_retry_ms, (int, float)) and not isinstance(raw_retry_ms, bool)
        else None
    )
    retry_after_seconds = _parse_retry_after_seconds(exc.headers, retry_after_ms)

    return BotRateLimitError(
        message=message,
        error_code=error_code or "ACTIVE_SESSION_LIMIT_EXCEEDED",
        details=details,
        retryable=retryable,
        retry_after_ms=retry_after_ms,
        retry_after_seconds=retry_after_seconds,
        upstream_status=exc.status,
    )


class TeClawAdapter(BaseEngineAdapter):
    """TeClaw 引擎 adapter —— WS 路径 ``/api/teclaw/ws``。"""

    engine_type = "teclaw"
    _WS_PATH = "/api/teclaw/ws"

    def session_consistency_key(
        self,
        *,
        tc_bot_id: str,
        user_id: str,
        run_id: str,
    ) -> str:
        """teclaw 亲和键格式：``agent:main:default:{run_id}:user:{user_id}``。"""
        return f"agent:main:default:{run_id}:user:{user_id}"

    async def create_adapter_session(
        self,
        *,
        session_client: Any,
        planned_id: str,
        user_id: str,
        metadata: dict[str, Any],
        bot_id: str,
        session_pending: bool = True,
    ) -> tuple[str, bool]:
        """teclaw：先探测 planned_id（sessionKey）是否存在，不存在以该 id 创建。

        ``session_pending`` 仅作调用方语义标注（显式 id / plan 值）；teclaw
        恒走探测——探测本身即存在性判断，显式 id 未落库时同样能补建。
        """
        try:
            await session_client.get_session(planned_id, self.engine_type)
            logger.info(
                "Adapter session already exists: session_id=%s, reusing", planned_id
            )
            return planned_id, True
        except Exception as e:
            logger.info(
                "Adapter session not found: session_id=%s, error=%s, creating new",
                planned_id,
                e,
            )
        try:
            adapter_session = await session_client.create_session(
                title=metadata.get("title", None),
                user_id=user_id,
                model=metadata.get("model", None),
                engine=self.engine_type,
                agent_id=bot_id,
                session_id=planned_id,
            )
        except aiohttp.ClientResponseError as exc:
            rate_limit_err = _translate_teclaw_session_error(exc)
            if rate_limit_err is not None:
                logger.warning(
                    "TeClaw session creation rate limited: bot_id=%s session_id=%s "
                    "status=%s code=%s retry_after_ms=%s",
                    bot_id,
                    planned_id,
                    exc.status,
                    rate_limit_err.error_code,
                    rate_limit_err.retry_after_ms,
                )
                raise rate_limit_err from exc
            raise
        adapter_session_id = adapter_session.id
        logger.info("Adapter session created: session_id=%s", adapter_session_id)
        return adapter_session_id, False
