"""Transport-agnostic MCP delivery helpers for DeviceSync services.

The helpers operate only on an injected transport and contain no concrete HTTP
client construction, so BaaS and provider-specific DeviceSync services can
share payload, retry, and result behavior.
"""
from __future__ import annotations

from collections.abc import Callable
import time
from typing import Any, Dict, List, Optional

from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.http_client import (
    HttpClientRequestError,
)
from agentclaw.community.core.devices.services.device_context import (
    DeviceOfflineError,
    is_no_active_devices_response,
    is_structured_offline_response,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasNoActiveDevicesError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.devices.services.mcp_device_payload import (
    DeviceMCPConfig,
    McpDeliveryReasonError,
    convert_to_device_format,
    format_safe_mcp_error_digest,
    http_status_safe_reason,
    is_already_exists_error,
)

logger = get_logger()

_TIMEOUT = 30  # seconds


def mcp_base_url_from_conn_info(conn_info: Dict[str, Any]) -> str:
    """Return the ``.../api/mcp`` base URL for a device's engine from its conn_info.

    Ported from the former ``ProdDeviceMCPSyncPlugin._get_base_url`` for callers
    that hold a raw conn_info dict (test/integration harnesses). The per-bot
    ``DeviceSync`` impls don't use this — Arca/Baas each compute their own
    base from construction-time state.

    - Arca / local: ``{conn_info['url']}/api/mcp``
    - BaaS: ``{baas_base_url}/api/v1/bots/{tenant}/{bot_uuid}/invoke-http/{port}/api/mcp``
    """
    if conn_info.get("device_provider") == "baas":
        baas_base_url = conn_info["baas_base_url"]
        tenant = conn_info.get("tenant", "")
        bot_uuid = conn_info["paas_device_id"]
        engine_port = conn_info["engine_port"]
        base = (
            f"{baas_base_url}/api/v1/bots/{tenant}/"
            f"{bot_uuid}/invoke-http/{engine_port}"
        )
    else:
        base = conn_info["url"]
    return f"{base}/api/mcp"


_MCP_PATH = "/api/mcp"
_MCP_RETRY_DELAYS_SECONDS = (1, 2, 4)
_RETRYABLE_MCP_STATUS_CODES = frozenset({500, 502, 503, 504})


def _request_with_transient_retry(
        request: Callable[[], Any],
        *,
        operation: str,
        server_code: str,
        stop_on_already_exists: bool = False,
) -> Any:
    """Execute one MCP device request across the bounded startup window.

    BaaS can expose a Bot before its engine Device is selectable, returning
    ``503 NO_ACTIVE_DEVICES`` for the first few seconds.  Retry only transport
    failures and retryable server responses; permanent 4xx responses are
    returned immediately for the operation-specific caller to handle.

    A structured offline envelope (``404 NO_ACTIVE_DEVICES``, machine-offline
    markers) is a steady state, not a transient one: it raises
    ``DeviceOfflineError`` with zero retries so the caller stops hammering a
    device that cannot answer and the projection degrades to ``PENDING``.

    Typed BaaS client errors raised while resolving the bot's http tunnel
    keep the distinctions ``BaasService.get_http_info`` already makes:
    ``BaasNoActiveDevicesError`` is the offline steady state (same
    ``DeviceOfflineError`` semantics as the structured envelope, dev's
    ``raise_if_unavailable`` maps it identically);
    ``BaasTransientServiceError`` is transport/5xx, so it joins the bounded
    retry window and terminal-classifies as ``BAAS_TRANSIENT_ERROR``; any
    other ``BaasServiceError`` is a bot-level API rejection that retries
    cannot fix and terminal-classifies as ``BAAS_API_ERROR``. The original
    exception class name rides along in the typed reason's bounded ``origin``
    so the credential-safe digest keeps the offline/transient/rejected
    distinctions instead of collapsing them into one token.

    Scope: this helper classifies only the exceptions ``BaasService
    .get_http_info`` raises while resolving the bot's http tunnel on the
    current MCP push/delete path — ``BaasNoActiveDevicesError``,
    ``BaasTransientServiceError`` and the base ``BaasServiceError``. A
    hypothetical retryable ``BaasServiceError`` subclass such as
    ``BaasDeviceRetryError`` (transport-level, default 502) is not raised on
    this path today; if a future transport raised one here it would fall
    through to the broad ``except BaasServiceError`` branch and be
    terminal-classified as ``BAAS_API_ERROR`` with zero retries. Add a typed
    sibling branch ahead of the broad catch before routing such a subclass
    through this helper, so it is not mis-bucketed as a bot-level rejection.

    Asymmetry note: the response path and the http-info resolution path treat
    ``NO_ACTIVE_DEVICES`` differently. On the *response* path, a structured
    ``404 NO_ACTIVE_DEVICES`` (or machine-offline envelope) is caught by
    ``is_structured_offline_response`` and folded to ``DeviceOfflineError``
    with zero retries; only ``503 NO_ACTIVE_DEVICES`` (and 500/502/504) enters
    the bounded retry window, terminal-classifying as ``NO_ACTIVE_DEVICES``
    when exhausted. On the *http-info resolution* path,
    ``BaasService.get_http_info`` raises ``BaasNoActiveDevicesError`` for both
    ``404`` and ``503`` ``NO_ACTIVE_DEVICES`` (and ``NO_DEVICES_FOUND``), so
    both fold to ``DeviceOfflineError`` with zero retries. The resolution-path
    503 fold is deliberate: a 503 while resolving the bot's tunnel is a steady
    state (the engine is not selectable yet), replayed by the next full
    convergence rather than retried in-request, matching
    ``device_read_errors.raise_if_unavailable``.
    """
    for attempt, delay_seconds in enumerate(
        (*_MCP_RETRY_DELAYS_SECONDS, None), start=1
    ):
        try:
            response = request()
        except BaasNoActiveDevicesError:
            # BaaS 已确认该 bot 当前无活跃设备：与下方结构化 404
            # NO_ACTIVE_DEVICES 封套同语义 —— 稳态而非故障。0 次重试，
            # DeviceOfflineError 让上游降级 PENDING（dev 的
            # device_read_errors.raise_if_unavailable 同样把它映射为离线）。
            raise DeviceOfflineError("Device is offline") from None
        except BaasTransientServiceError as error:
            # BaaS 传输/5xx：类型契约即「稍后可能成功」，与可重试服务端
            # 响应同语义 —— 参与有界重试窗口；耗尽后归一为独立有界
            # reason（区别于 bot 级 BAAS_API_ERROR），原始类名经 bounded
            # origin 进入 digest，保住 transient 信号。
            if delay_seconds is None:
                raise McpDeliveryReasonError(
                    "BAAS_TRANSIENT_ERROR",
                    f"{operation} MCP failed after {attempt} attempts: "
                    f"{type(error).__name__}",
                    origin=type(error).__name__,
                ) from None
            error_detail = f"request_error={type(error).__name__}"
        except BaasServiceError as error:
            # BaaS API 在解析/调用该 bot 的 http-info 时直接报错（bot 级错误
            # 码，如 bot 未激活/绑定不存在）：既不是传输层瞬时故障，也不是
            # 设备侧 HTTP 响应封套。0 次重试立即终止，并归一为有界 reason，
            # 避免 catch-all 只记类名造成不可诊断的逐 MCP ERROR 风暴。
            raise McpDeliveryReasonError(
                "BAAS_API_ERROR",
                f"{operation} MCP failed: BaaS API rejected the request "
                f"({type(error).__name__})",
                origin=type(error).__name__,
            ) from None
        except HttpClientRequestError as error:
            if delay_seconds is None:
                safe_reason = (
                    "TIMEOUT"
                    if "timeout" in type(error).__name__.lower()
                    else "NETWORK_ERROR"
                )
                raise McpDeliveryReasonError(
                    safe_reason,
                    f"{operation} MCP failed after {attempt} attempts: {type(error).__name__}",
                ) from None
            error_detail = f"request_error={type(error).__name__}"
        else:
            if is_structured_offline_response(response):
                # 404 NO_ACTIVE_DEVICES 说明设备根本不在线,重试不会成功;
                # MACHINE_OFFLINE 等结构化离线标记同义。0 次重试直接终止。
                raise DeviceOfflineError("Device is offline")
            response_error = Exception(
                f"{operation} failed: {response.status_code}, {response.text}"
            )
            if stop_on_already_exists and is_already_exists_error(response_error):
                return response
            if response.status_code not in _RETRYABLE_MCP_STATUS_CODES:
                return response
            reason = (
                "NO_ACTIVE_DEVICES"
                if "NO_ACTIVE_DEVICES" in response.text
                else f"HTTP_{response.status_code}"
            )
            if delay_seconds is None:
                raise McpDeliveryReasonError(
                    reason,
                    f"{operation} MCP failed after {attempt} attempts: {reason}",
                )
            error_detail = f"reason={reason}"

        logger.warning(
            "[mcp_transport] transient MCP delivery failure; retrying "
            "operation=%s server_code=%s attempt=%d delay_seconds=%d error=%s",
            operation.lower(),
            server_code,
            attempt,
            delay_seconds,
            error_detail,
        )
        time.sleep(delay_seconds)

    raise AssertionError("MCP retry loop must return or raise")


def probe_mcp(
        transport: Any,
        server_code: str,
) -> bool:
    """探测设备引擎，确认 MCP 是否已安装（``GET /api/mcp/{server_code}`` == 200）。"""
    try:
        response = transport.get(f"{_MCP_PATH}/{server_code}")
        return response.status_code == 200
    except Exception as e:
        logger.warning("[mcp_transport] 探测设备上的 MCP %s 失败: %s", server_code, e)
        return False


def filter_servers(
        transport: Any,
        mcp_servers: List[Dict[str, Any]],
) -> bool:
    """全量同步：声明当前 skillset 所用的全部 MCP 到设备（filter-servers）。"""
    try:
        def get_server_code(mcp):
            return mcp.get("server_code") or mcp.get("serverCode")

        server_codes = [get_server_code(s) for s in mcp_servers if get_server_code(s)]

        response = _request_with_transient_retry(
            lambda: transport.post(
                    f"{_MCP_PATH}/filter-servers",
                    json={"server_codes": server_codes},
            ),
            operation="Declare",
            server_code=f"scope:{len(server_codes)}",
        )

        if response.status_code == 200:
            result = response.json()
            if result.get("success"):
                logger.info("[mcp_transport] Declared %s MCP servers to device", len(server_codes))
                return True
            else:
                logger.error("[mcp_transport] filter-servers failed: %s", result.get("message"))
                return False
        else:
            if is_no_active_devices_response(response):
                # 无活跃设备是稳态而非故障：没有在线引擎可接收声明，白名单空投
                # 即已满足期望状态。降为 warning 避免污染 ERROR 级告警（CDO
                # ONLINE_ERROR 误报），并返回 True 防止上游 MCPSyncService 把
                # 期望状态当作“声明失败”再噪一次。
                # 注意：404 NO_ACTIVE_DEVICES 现在在重试层就被短路成
                # DeviceOfflineError，本分支只保留给未来未走重试层的调用点。
                logger.warning(
                    "[mcp_transport] filter-servers skipped: no active devices "
                    "(expected steady state), server_codes=%s",
                    server_codes,
                )
                return True
            logger.error("[mcp_transport] filter-servers error: %s, %s", response.status_code, response.text)
            return False

    except DeviceOfflineError:
        # 设备离线是稳态（无活跃设备 / 机器离线），与 404 NO_ACTIVE_DEVICES
        # 同语义：白名单空投即满足期望状态。降为 warning，返回 True 防止
        # 上游把期望状态当作“声明失败”再噪一次。
        logger.warning(
            "[mcp_transport] filter-servers skipped: device offline "
            "(expected steady state), server_codes=%s",
            server_codes,
        )
        return True

    except HttpClientRequestError as e:
        logger.exception("[mcp_transport] Failed to sync all MCPs: %s", e)
        return False
    except Exception as e:
        logger.exception("[mcp_transport] Unexpected error during sync all: %s", e)
        return False


def push_single_mcp(
        transport: Any,
        mcp_data: Dict[str, Any],
        *,
        api_key: Optional[str] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        endpoint_env: str = "PROD",
        transport_protocol: Optional[str] = None,
        url_override: Optional[str] = None,
        strict_transport_protocol: bool = False,
) -> bool:
    """增量同步：将单个 MCP 添加（或更新）到设备。"""
    try:
        config = convert_to_device_format(
            mcp_data, api_key=api_key, custom_headers=custom_headers,
            endpoint_env=endpoint_env, transport_protocol=transport_protocol,
            url_override=url_override,
            strict_transport_protocol=strict_transport_protocol,
        )

        try:
            _create_mcp(transport, config)
            logger.info("[mcp_transport] Created MCP %s on device", config.server_code)
        except Exception as e:
            if is_already_exists_error(e):
                logger.info("[mcp_transport] MCP %s already exists, updating...", config.server_code)
                _update_mcp(transport, config)
                logger.info("[mcp_transport] Updated MCP %s on device", config.server_code)
            else:
                raise

        return True

    except DeviceOfflineError:
        # 设备离线是稳态：上游把整批投递降级为 PENDING,等待设备上线后自动
        # 重投。不进 ERROR 通道,避免离线设备把告警刷成噪音。
        logger.warning(
            "[mcp_transport] Device offline while syncing MCP %s; "
            "delivery stays pending until the device reconnects",
            mcp_data.get("server_code") or mcp_data.get("serverCode"),
        )
        raise
    except HttpClientRequestError as e:
        # Log only the credential-safe digest (never raw exception text, which
        # may carry sensitive URLs or auth material), and raise a typed reason.
        logger.error(
            "[mcp_transport] Failed to sync single MCP: %s",
            format_safe_mcp_error_digest(e),
        )
        safe_reason = (
            "TIMEOUT" if "timeout" in type(e).__name__.lower() else "NETWORK_ERROR"
        )
        sc = mcp_data.get("server_code") or mcp_data.get("serverCode")
        raise McpDeliveryReasonError(safe_reason, f"Network error syncing {sc}") from None
    except Exception as e:
        # 消息前缀与 digest 保持既有签名（线上告警按该前缀聚合）；尾部附
        # server_code 便于按 MCP 聚合诊断（沿 AC-18：只记 server_code，不记
        # 完整 config；不落原始异常文本）。
        logger.error(
            "[mcp_transport] Unexpected error during sync single: %s (server_code=%s)",
            format_safe_mcp_error_digest(e),
            mcp_data.get("server_code") or mcp_data.get("serverCode"),
        )
        raise


def remove_mcp(
        transport: Any,
        server_code: str,
) -> bool:
    """从设备删除单个 MCP 配置。"""
    try:
        _delete_mcp(transport, server_code)
        logger.info("[mcp_transport] Removed MCP %s from device", server_code)
        return True
    except DeviceOfflineError:
        # 设备离线是稳态：删除将由后续全量收敛重放。不进 ERROR 通道。
        logger.warning(
            "[mcp_transport] Device offline while removing MCP %s; "
            "removal replays on the next full convergence",
            server_code,
        )
        return False
    except McpDeliveryReasonError as error:
        # 类型化删除失败（bot 级 BaaS 拒绝 / 瞬时耗尽等）必须如实记为失败（False），
        # 而非被 _delete_mcp 的 catch-all 吞成删除成功。_delete_mcp 已把类型化 reason
        # 透传上来,此处记录凭据安全的 digest（与 Create 路径在 push_single_mcp 落
        # digest 一致）：reason + 原始类名,不落原始 BaaS message / URL / 凭据。
        logger.error(
            "[mcp_transport] Failed to remove MCP %s from device: %s",
            server_code,
            format_safe_mcp_error_digest(error),
        )
        return False
    except Exception as e:
        # 非类型化、非离线的意外（如 transport 抛出 KeyError 等）：只记类型名
        # （format_safe_mcp_error_digest 对非 typed 返回 type(e).__name__），不落
        # 原始异常文本（可能携带 URL/凭据），并如实记失败（False），不再冒泡为
        # 删除成功。与 Create 路径的 catch-all 摘要一致。
        logger.error(
            "[mcp_transport] Failed to remove MCP %s from device: %s",
            server_code,
            format_safe_mcp_error_digest(e),
        )
        return False


def _create_mcp(transport: Any, config: DeviceMCPConfig):
    """Create MCP with retry (409 不重试，直接抛出)."""
    response = _request_with_transient_retry(
        lambda: transport.post(_MCP_PATH, json=config.to_dict()),
        operation="Create",
        server_code=config.server_code,
        stop_on_already_exists=True,
    )
    if response.status_code in [200, 201]:
        return
    error = Exception(f"Create failed: {response.status_code}, {response.text}")
    if is_already_exists_error(error):
        raise Exception(f"Create failed: {response.status_code}, MCP server already exists")
    raise McpDeliveryReasonError(
        http_status_safe_reason(response.status_code),
        f"Create failed: {response.status_code}",
    )


def _update_mcp(transport: Any, config: DeviceMCPConfig):
    """Update MCP with retry."""
    path = f"{_MCP_PATH}/{config.server_code}"
    response = _request_with_transient_retry(
        lambda: transport.put(path, json=config.to_dict()),
        operation="Update",
        server_code=config.server_code,
    )
    if response.status_code in [200, 201]:
        return
    raise McpDeliveryReasonError(
        http_status_safe_reason(response.status_code),
        f"Update failed: {response.status_code}",
    )


def _delete_mcp(transport: Any, server_code: str):
    """Delete MCP with retry."""
    path = f"{_MCP_PATH}/{server_code}"
    try:
        response = _request_with_transient_retry(
            lambda: transport.delete(path),
            operation="Delete",
            server_code=server_code,
        )
        if response.status_code in [200, 204, 404]:
            return
        # 与 _create_mcp / _update_mcp 对齐：非 2xx（如 400/401/403）也归一为有界
        # reason（http_status_safe_reason），不把 response.text（可能携带
        # URL/body/凭据）拼进异常字符串。该 typed reason 经下方
        # McpDeliveryReasonError 分支透传 remove_mcp，据安全 digest 记失败。
        raise McpDeliveryReasonError(
            http_status_safe_reason(response.status_code),
            f"Delete failed: {response.status_code}",
        )
    except DeviceOfflineError:
        # 设备离线是稳态:让 remove_mcp 以 warning 处理，不进 ERROR 通道。
        logger.warning(
            "[_delete_mcp] Device offline while deleting MCP %s", server_code
        )
        raise
    except McpDeliveryReasonError:
        # 保留重试层的类型化 reason（BAAS_API_ERROR / BAAS_TRANSIENT_ERROR）与
        # bounded origin 并上抛，不进下方 catch-all 被吞成仅类名摘要。上抛后由
        # remove_mcp 以凭据安全的 digest 记录（与 Create 路径在 push_single_mcp
        # 落 digest 一致），并如实记失败。原始 BaaS message / URL / 凭据不落日志。
        raise
    except Exception:
        # 不再吞掉删除失败让其冒泡为成功：透传给 remove_mcp 的 catch-all 据安全
        # digest 如实记失败（False），原始异常文本（可能携带 URL/凭据）不落
        # 日志。404 已在上方 status check 作为成功返回，到这里的为非稳态、非
        # 类型化的真正异常。此处只透传不再记 ERROR —— 删除失败的日志归口由
        # remove_mcp 统一落一次（避免同一非类型化删除失败在 _delete_mcp 与
        # remove_mcp 各记一行 ERROR 造成日志噪声）。
        raise
