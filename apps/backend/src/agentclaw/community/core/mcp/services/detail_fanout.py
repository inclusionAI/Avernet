"""一批 MCP 详情的并发投递:限流、异常兜底、成功/失败归类。

``MCPSyncService`` 有两条链路要把一批 MCP 详情推到**同一台**设备:
``_sync_mcp_details``(自己去 ``BotMCPProvider`` collect 列表)与
``sync_mcp_details_for_bot``(caller 给定 desired state)。两者只有入口和
并发上限不同,投递与结果归类完全一致,放这里共用。
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from agentclaw.community.core.devices.services.device_context import (
    DeviceOfflineError,
)
from agentclaw.community.core.devices.services.mcp_device_payload import (
    format_safe_mcp_error_digest,
    is_payload_prep_delivery_failure,
)
from agentclaw.community.core.mcp.services.detail_delivery import McpDetailNotDispatchedError
from agentclaw.community.log import get_logger
from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError

logger = get_logger()


def server_code_of(mcp: dict[str, Any]) -> str:
    """取 server_code —— MCP Center 给 camelCase,内部流转是 snake_case。"""
    return mcp.get("server_code") or mcp.get("serverCode") or ""


@dataclass(frozen=True, slots=True)
class McpDetailBatchOutcome:
    successes: list[dict[str, Any]]
    failures: list[dict[str, Any]]
    delivery_uncertain: bool


async def fan_out_mcp_details(
    *,
    mcps: list[dict[str, Any]],
    push_one: Callable[[dict[str, Any]], Awaitable[bool]],
    concurrency: int,
    bot_id: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    outcome = await deliver_mcp_detail_batch(
        mcps=mcps, push_one=push_one, concurrency=concurrency, bot_id=bot_id,
    )
    return outcome.successes, outcome.failures


async def deliver_mcp_detail_batch(
    *,
    mcps: list[dict[str, Any]],
    push_one: Callable[[dict[str, Any]], Awaitable[bool]],
    concurrency: int,
    bot_id: str,
) -> McpDetailBatchOutcome:
    """并发投递详情并等待全部回执，区分准备失败与投递结果未知。

    并发上限有两条理由,缺一不可:每条投递最终是一次设备侧阻塞 HTTP,放开会把
    单台引擎压垮;而投递经 ``asyncio.to_thread`` 落到 event loop 的默认线程池
    (``min(32, cpu_count + 4)``,全进程共享),放开也只是排队,并挤占其它
    ``to_thread`` 调用方。

    ``return_exceptions=True``:单条失败不能把兄弟任务留成 orphan——否则它们会在
    本函数返回后继续往设备投递。``CancelledError`` 来自上层,必须向上抛。

    ``DeviceOfflineError`` 是稳态而非逐条故障:同一台设备的剩余 MCP 不再继续
    投递(事件门保持后入项不发出),异常原样上抛,由上层投影
    (``PerDomainRuntimeProjection._apply_mcp_projection``)降级为 PENDING,
    全程不落 ERROR 级日志。
    """
    semaphore = asyncio.Semaphore(concurrency)
    offline_seen = asyncio.Event()

    async def deliver(mcp: dict[str, Any]) -> bool:
        async with semaphore:
            server_code = server_code_of(mcp)
            if not server_code:
                logger.warning(
                    "[MCPSyncService] 跳过无 server_code 的 MCP, bot_id=%s, mcp=%s",
                    bot_id, mcp,
                )
                raise McpDetailNotDispatchedError()
            if offline_seen.is_set():
                # 设备已被兄弟任务证实离线:不再向同一台设备发出剩余写请求。
                # 结果分类不会到达——下方 gather 后统一上抛离线异常。
                logger.info(
                    "[MCPSyncService] 设备离线,跳过剩余 MCP 投递: bot_id=%s, server_code=%s",
                    bot_id, server_code,
                )
                return False
            try:
                return await push_one(mcp)
            except (McpDetailNotDispatchedError, SkillSetControlPlaneConflictError):
                raise
            except DeviceOfflineError as e:
                offline_seen.set()
                # 稳态:等待设备上线的正常状态,消除 ERROR 级告警噪音。
                logger.warning(
                    "[MCPSyncService] 设备离线,中止本 bot 剩余 MCP 投递: "
                    "bot_id=%s, server_code=%s, error=%s",
                    bot_id, server_code, format_safe_mcp_error_digest(e),
                )
                raise
            except Exception as e:
                # Emit only the bounded safe reason for typed delivery errors
                # and class-name-only for everything else, keeping error
                # aggregation actionable without leaking URLs or credentials.
                #
                # A payload-prep delivery failure (e.g. MISSING_ENDPOINT — the
                # MCP Center has no usable endpoint for the target env) is a
                # steady-state config skip, not a runtime fault; treat it like
                # a offline device and warn instead of ERROR so it does not
                # pollute the CDO ONLINE_ERROR alert channel.
                if is_payload_prep_delivery_failure(e):
                    logger.warning(
                        "[MCPSyncService] 跳过 %s 同步: bot_id=%s, error=%s "
                        "(no usable endpoint; check MCP Center config)",
                        server_code, bot_id, format_safe_mcp_error_digest(e),
                    )
                else:
                    logger.error(
                        "[MCPSyncService] 同步 %s 异常, bot_id=%s, error=%s",
                        server_code, bot_id, format_safe_mcp_error_digest(e),
                    )
                return False

    results = await asyncio.gather(
        *(deliver(mcp) for mcp in mcps), return_exceptions=True
    )

    # Cancellation retains priority, even when a sibling reports a conflict.
    for result in results:
        if isinstance(result, asyncio.CancelledError):
            raise result
    # Wait for siblings before returning a typed Bot-wide compose conflict.
    for result in results:
        if isinstance(result, SkillSetControlPlaneConflictError):
            raise result
    # A bot confirmed offline degrades the whole batch to one typed result;
    # every remaining write to that device was already skipped above.
    for result in results:
        if isinstance(result, DeviceOfflineError):
            raise result

    successes: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    delivery_uncertain = False
    for mcp, result in zip(mcps, results, strict=True):
        if isinstance(result, asyncio.CancelledError):
            raise result
        if isinstance(result, Exception):
            logger.error(
                "[MCPSyncService] 任务异常 %s, bot_id=%s, error=%s",
                server_code_of(mcp), bot_id, format_safe_mcp_error_digest(result),
            )
            failures.append(mcp)
            if not isinstance(result, McpDetailNotDispatchedError):
                delivery_uncertain = True
        elif result:
            successes.append(mcp)
            if result is not True:
                delivery_uncertain = True
        else:
            failures.append(mcp)
            delivery_uncertain = True
    return McpDetailBatchOutcome(successes, failures, delivery_uncertain)
