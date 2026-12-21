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

# Structured device-offline markers carried in the BaaS error envelope
# (``detail.error`` / ``detail.error_code``). Their presence proves the
# target device cannot answer, so retrying within the transient window only
# multiplies doomed device writes; they short-circuit to the provider-neutral
# ``DeviceOfflineError`` instead.
_DEVICE_OFFLINE_RESPONSE_MARKERS: tuple[str, ...] = (
    "MACHINE_OFFLINE",
    "MACHINE_NOT_CONNECTED",
    "MACHINE_NOT_FOUND",
    "INSTANCE_NOT_ASSIGNED",
    "DEVICE_OFFLINE",
)


def _is_device_offline_response(response: Any) -> bool:
    """A non-2xx envelope that identifies the target machine/device itself."""
    status_code = getattr(response, "status_code", None)
    if status_code is not None and 200 <= status_code < 300:
        return False
    text = getattr(response, "text", "") or ""
    return any(marker in text for marker in _DEVICE_OFFLINE_RESPONSE_MARKERS)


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
    """
    for attempt, delay_seconds in enumerate(
        (*_MCP_RETRY_DELAYS_SECONDS, None), start=1
    ):
        try:
            response = request()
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
            if _is_no_active_devices_response(response) or _is_device_offline_response(response):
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


def _is_no_active_devices_response(response: Any) -> bool:
    """``404 NO_ACTIVE_DEVICES`` = bot 当前没有任何活跃设备（稳态，非瞬时故障）。

    与启动窗口内的 ``503 NO_ACTIVE_DEVICES``（由
    ``_request_with_transient_retry`` 重试消化）不同：404 说明设备根本不在线，
    重试不会成功。BaaS 侧把「无活跃设备」按 404 detail.error=NO_ACTIVE_DEVICES
    返回，属可空投的期望状态，不应按 ERROR 级故障处理。
    """
    text = response.text or ""
    return response.status_code == 404 and "NO_ACTIVE_DEVICES" in text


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
            if _is_no_active_devices_response(response):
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
        logger.error(
            "[mcp_transport] Unexpected error during sync single: %s",
            format_safe_mcp_error_digest(e),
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
    except Exception as e:
        logger.error("[mcp_transport] Failed to remove MCP %s from device: %s", server_code, e)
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
        raise Exception(f"Delete failed: {response.status_code}, {response.text}")
    except DeviceOfflineError:
        # 设备离线是稳态:让 remove_mcp 以 warning 处理，不进 ERROR 通道。
        logger.warning(
            "[_delete_mcp] Device offline while deleting MCP %s", server_code
        )
        raise
    except Exception as error:
        logger.error("[_delete_mcp] Failed: %s", error)
