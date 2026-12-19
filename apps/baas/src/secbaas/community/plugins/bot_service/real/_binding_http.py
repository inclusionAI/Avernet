"""Shared HTTP primitives for the bot-service ``real`` plugin family.

从 ``real/_plugin.py`` 抽出的模块级 helper：binding 单次请求、瞬时错误
退避重试、信封校验错误映射。归属冻结架构门禁的定点收敛（``_plugin.py``
≤1053 行、``_get_binding_raw`` ≤55 行），对调用方错误契约保持不变：
PaasError 直抛、取消直抛、传输类瞬时错误按预算退避重试、其余意外异常
由调用处 ``except Exception`` 兜底包装。
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
from pydantic import ValidationError

from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.logger import get_logger
from secbaas.community.spi.bot_service import BotBindingData, Result

logger = get_logger("plugin-bot-service")

_BINDING_MAX_ATTEMPTS = 3
_BINDING_RETRY_DELAY_SECONDS = 0.5
_BINDING_RETRY_BACKOFF_FACTOR = 2.0
_BINDING_RETRY_MAX_DELAY_SECONDS = 2.0
# P2：binding位于 deliver_message→_resolve_bot_route→resolve_binding 的
# 同步请求链上，重试链路必须有整体时间预算；默认单次超时 10s、退避
# 0.5/1.0s 时，3 次 attempt 最坏约 31.5s（BASE 两 attempt 约 20.1s）。
# 预算确保超时型错误整链最坏耗时回落到与 BASE 相当的 ~20s 量级。
_BINDING_RETRY_DEADLINE_SECONDS = 20.0


def _binding_retry_delay(attempt: int) -> float:
    """Exponential backoff between binding request attempts.

    attempt is 1-based: the delay before re-issuing after the Nth failed
    attempt grows as ``base * factor**(attempt - 1)``, capped so a single
    binding lookup cannot stall ``deliver_message`` for too long.
    """
    exponent = _BINDING_RETRY_BACKOFF_FACTOR ** (attempt - 1)
    delay = _BINDING_RETRY_DELAY_SECONDS * exponent
    return min(delay, _BINDING_RETRY_MAX_DELAY_SECONDS)


def _validation_error_to_paas(e: ValidationError) -> PaasError:
    """Map an envelope-validation failure to PaasError.

    只透出字段路径（loc）不透出字段值——避免把 Principal / 连接 token 等
    敏感内容带进异常消息和日志。
    """
    errors = e.errors()
    first_loc = errors[0]["loc"] if errors else ()
    return PaasError(
        ErrorCode.PLATFORM_ERROR,
        f"AgentClaw response does not match the envelope contract "
        f"({len(errors)} error(s), first at {first_loc})",
    )


async def _raise_for_http_error(
    response: aiohttp.ClientResponse,
) -> None:
    """Map HTTP status to PaasError. Raises on 4xx / 5xx."""
    if response.status < 400:
        return
    try:
        body: dict[str, Any] = await response.json()
        message = body.get("message", body.get("error", ""))
    except Exception:
        message = await response.text()

    if response.status in (401, 403):
        raise PaasError(
            ErrorCode.AUTH_FAILED,
            f"auth failed (HTTP {response.status}): {message}",
        )
    if response.status == 429:
        raise PaasError(
            ErrorCode.RATE_LIMITED,
            f"rate limited: {message}",
        )
    if 400 <= response.status < 500:
        raise PaasError(
            ErrorCode.CONFIG_INVALID,
            f"client error (HTTP {response.status}): {message}",
        )
    if response.status >= 500:
        raise PaasError(
            ErrorCode.PLATFORM_ERROR,
            f"server error (HTTP {response.status}): {message}",
        )


async def _request_binding_once(
    session: aiohttp.ClientSession,
    url: str,
    params: dict[str, str],
    headers: dict[str, str],
    timeout_seconds: float,
) -> Result[BotBindingData]:
    """Issue one GET binding request and validate the typed envelope.

    timeout_seconds 由调用方按 min(默认单次超时, 剩余预算) 计算，保证
    超时型错误不会把 binding 重试链路拖出 _BINDING_RETRY_DEADLINE 预算
    上界；下限 0.05s 只为避免负值/零值超时被 aiohttp 当成非法配置。
    """
    async with session.get(
        url,
        params=params,
        headers=headers,
        timeout=aiohttp.ClientTimeout(total=max(timeout_seconds, 0.05)),
    ) as resp:
        await _raise_for_http_error(resp)
        raw: Any = await resp.json()
        logger.debug(
            "[bot-service] get_binding url=%s params=%s status=%d",
            url,
            params,
            resp.status,
        )
    try:
        return Result[BotBindingData].model_validate(raw)
    except ValidationError as e:
        raise _validation_error_to_paas(e) from e


async def _retry_binding_or_raise(
    exc: Exception,
    *,
    attempt: int,
    budget_left: float,
    bot_id: str,
    stage: str,
) -> None:
    """瞬时 binding 请求错误的统一处理：预算内退避重试，否则抛最终归因错误。

    - ValueError 覆盖 resp.json() 对 200 + 非法 JSON body 抛出的
      JSONDecodeError，与同插件兄弟方法 (TimeoutError, aiohttp.ClientError,
      ValueError) 元组保持一致，避免该场景裸穿成非 PaasError 弱化上层归因。
    - 相对 BASE（``except BaseException`` 对任意非 PaasError 一律重试）有意
      收窄为仅传输类瞬时错误重试：非瞬时意外异常重试无收益、只会放大故障
      窗口，其归因由调用处 except Exception 兜底保持不变。
    - 最终失败 / 预算耗尽时消息必须带异常类型与目标维度：线上只看到
      “Error in aiohttp request” 无法分辨超时/连接重置/服务端断连，
      排障需要可归因的错误面。
    """
    if attempt < _BINDING_MAX_ATTEMPTS and budget_left > 0:
        delay = _binding_retry_delay(attempt)
        logger.warning(
            "[bot-service] get_binding transient request error; "
            "retrying attempt=%d/%d delay=%.2fs bot_id=%s stage=%s "
            "error=%s: %s",
            attempt,
            _BINDING_MAX_ATTEMPTS,
            delay,
            bot_id,
            stage,
            type(exc).__name__,
            exc,
        )
        await asyncio.sleep(delay)
        return
    raise PaasError(
        ErrorCode.PLATFORM_UNAVAILABLE,
        f"binding request failed: {type(exc).__name__}: {exc} "
        f"(bot_id={bot_id}, stage={stage}, attempts={attempt})",
    ) from exc
