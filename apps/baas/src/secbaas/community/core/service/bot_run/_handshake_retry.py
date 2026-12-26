"""建连握手「被对端干净关闭」瞬态窗口的有界等待重试。

设备发布/重启会短暂撕除代理桥（实测 ~10s–2m30s）：原生 WS 已建立、
connect 握手请求挂起时连接被干净关闭（WebSocketCleanCloseError）。
本模块只对该签名重试——升级期鉴权拒绝、握手超时、连接被拒等失败
立即上抛保持快速失败；重试发生在任何 chat 帧写出之前，不重放请求。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from secbaas.community.logger import get_logger

from ._chat_errors import WebSocketCleanCloseError

if TYPE_CHECKING:
    from ._async_chat_client import AsyncChatClient

logger = get_logger("core-bot-run")

# 退避（秒）：首次等待 1s，此后 5 倍增长、5s 封顶
_BACKOFF_START_SECONDS = 1.0
_BACKOFF_FACTOR = 5.0
_BACKOFF_MAX_SECONDS = 5.0
# 重试前重铸 proxypass token 的超时（与 transport 层 reconnect 的 mint 同档）
_MINT_TIMEOUT_SECONDS = 10.0


async def connect_with_handshake_retry(
    attempt_factory: Callable[[dict[str, str] | None], Awaitable[AsyncChatClient]],
    *,
    headers: dict[str, str] | None,
    budget_seconds: float,
    sandbox_id: str,
    token_minter: Callable[[], Awaitable[str]] | None = None,
) -> AsyncChatClient:
    """对单次建连尝试做有界等待重试，仅覆盖干净关闭签名。

    预算只约束等待间隔：最后一次尝试仍可跑完一个握手超时，故为下界
    而非硬上限；预算 0 完全保留一次性建连旧行为。重试持有调用方的
    per-key lock（同 sandbox 并发请求跟随本次等待，不放大建连数）。
    """
    if budget_seconds <= 0:
        return await attempt_factory(headers)

    deadline = time.monotonic() + budget_seconds
    backoff = _BACKOFF_START_SECONDS
    attempt_headers = headers
    attempt_no = 0
    while True:
        attempt_no += 1
        try:
            return await attempt_factory(attempt_headers)
        except WebSocketCleanCloseError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "[ChatClientPool] Handshake retry budget exhausted: "
                    "sandbox=%s, attempts=%d, budget=%.1fs",
                    sandbox_id,
                    attempt_no,
                    budget_seconds,
                )
                raise
            # 重试用新 transport + 新 client；对 proxypass 目标先重铸
            # token（JWT TTL ~120s 小于默认预算，避免重试带着过期凭据
            # 命中升级期鉴权拒绝）；mint 失败沿用最近一次有效 header。
            attempt_headers = dict(headers or {})
            await remint_proxypass_token(attempt_headers, token_minter)
            delay = min(backoff, remaining)
            logger.warning(
                "[ChatClientPool] Connect handshake closed cleanly "
                "(device restart window?), retrying: sandbox=%s, "
                "attempt=%d, backoff=%.1fs, remaining=%.1fs",
                sandbox_id,
                attempt_no,
                delay,
                remaining,
            )
            await asyncio.sleep(delay)
            backoff = min(backoff * _BACKOFF_FACTOR, _BACKOFF_MAX_SECONDS)


async def remint_proxypass_token(
    headers: dict[str, str],
    token_minter: Callable[[], Awaitable[str]] | None,
) -> None:
    """握手重试前重铸 proxypass token，语义对齐 transport 层 reconnect。

    mint 异常、超时或空结果（直连/无凭据目标）时本次尝试沿用初始
    header 快照，绝不静默清掉已有 token；≥3 次尝试同样从初始快照
    重建——最终失败由重试预算显式上抛。
    """
    if token_minter is None:
        return
    try:
        token = await asyncio.wait_for(
            token_minter(),
            timeout=_MINT_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.warning(
            "proxypass re-mint before handshake retry failed; using last-known token",
            exc_info=True,
        )
        return
    if token:
        headers["x-proxypass-token"] = token
