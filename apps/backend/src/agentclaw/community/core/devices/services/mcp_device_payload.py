"""Transport-neutral MCP payload shaping for device delivery.

Only non-sensitive metadata is logged; tokens, authorization headers, cookies,
and complete MCP configurations are never written to logs.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from agentclaw.community.log import get_logger

logger = get_logger()

ALLOWED_MCP_DELIVERY_REASONS: frozenset[str] = frozenset({
    "HTTP_4XX",
    "HTTP_500",
    "HTTP_502",
    "HTTP_503",
    "HTTP_504",
    "HTTP_ERROR",
    "NO_ACTIVE_DEVICES",
    "MISSING_ENDPOINT",
    "TIMEOUT",
    "NETWORK_ERROR",
    "INVALID_RESPONSE",
    "PAYLOAD_PREPARE_FAILED",
})

#: Typed delivery reasons raised *before* any device round trip because the
#: requested MCP has no usable endpoint for the target env in MCP Center.
#: This is a deterministic config-level skip, not a transport/runtime fault:
#: MCP Center simply hasn't published the endpoint (and may never). Like an
#: offline machine, it is a known steady state, so callers de-escalate it to
#: WARNING instead of the ERROR-level alerting channel — see
#: ``DeviceOfflineError`` handling. Transport-level reasons (HTTP_*,
#: NETWORK_ERROR, TIMEOUT ...) stay ERROR, since they signal a real delivery
#: failure worth aggregating.
#:
#: ``PAYLOAD_PREPARE_FAILED`` is intentionally NOT included here: it has no
#: raise site today, and if it is introduced later for an actual payload /
#: serialization defect it should surface at ERROR until given an explicit
#: warning path — silently downgrading it would mask a real bug.
PAYLOAD_PREP_DELIVERY_REASONS: frozenset[str] = frozenset({"MISSING_ENDPOINT"})


class McpDeliveryReasonError(RuntimeError):
    """Typed MCP delivery failure carrying a bounded, secret-free reason code.

    Only ``safe_reason`` from ``ALLOWED_MCP_DELIVERY_REASONS`` may be emitted
    in catch-all failure logs; arbitrary exception text (which may contain
    URLs, headers, response bodies, or credentials) is never logged.
    """

    def __init__(self, safe_reason: str, message: str = "") -> None:
        if safe_reason not in ALLOWED_MCP_DELIVERY_REASONS:
            raise ValueError(f"Unsupported MCP delivery reason code: {safe_reason!r}")
        self.safe_reason = safe_reason
        super().__init__(message or safe_reason)


def http_status_safe_reason(status_code: int) -> str:
    """Map an HTTP status code to a bounded safe MCP delivery reason code."""
    if status_code in (500, 502, 503, 504):
        return f"HTTP_{status_code}"
    if 400 <= status_code < 500:
        return "HTTP_4XX"
    return "HTTP_ERROR"


def format_safe_mcp_error_digest(exc: BaseException) -> str:
    """Return a credential-safe error digest for MCP sync failure logs.

    Typed ``McpDeliveryReasonError`` instances expose their fixed enum
    ``safe_reason``. Every other exception strictly returns ``type(exc).__name__``
    so untrusted URLs, tokens, headers, or upstream bodies never leak into logs.
    """
    if isinstance(exc, McpDeliveryReasonError):
        return f"{type(exc).__name__} ({exc.safe_reason})"
    return type(exc).__name__


def is_payload_prep_delivery_failure(exc: BaseException) -> bool:
    """True if ``exc`` is a typed delivery failure caused by a config-level
    payload-preparation skip rather than a transport/runtime fault.

    The reason is one of :data:`PAYLOAD_PREP_DELIVERY_REASONS` — currently
    only ``MISSING_ENDPOINT`` (the MCP Center has no usable endpoint for the
    requested env). The caller still re-raises ``exc`` so the per-MCP /
    per-Bot projection records the skip, but logs it at WARNING — the same
    treatment given an offline device — so a steady-state config gap does not
    pollute the ERROR-level alerting channel. Transport-level
    ``McpDeliveryReasonError`` reasons stay ERROR, since they signal a real
    delivery failure worth aggregating.
    """
    return (
        isinstance(exc, McpDeliveryReasonError)
        and exc.safe_reason in PAYLOAD_PREP_DELIVERY_REASONS
    )


def log_mcp_delivery_failure(
    logger,
    exc: BaseException,
    warn_template: str,
    warn_context: tuple,
    error_template: str,
    error_context: tuple,
) -> None:
    """Log a typed delivery failure at the level matching its reason code.

    ``MISSING_ENDPOINT`` (the MCP Center has no usable endpoint for the target
    env) is a steady-state config skip, not a runtime fault: warn so it stays
    off the ERROR-level alerting channel, like an offline device. Transport /
    runtime reasons stay ERROR so real delivery failures keep surfacing for
    error aggregation. The caller still re-raises ``exc`` so the per-MCP /
    per-Bot projection records the skip.

    The credential-safe digest (:func:`format_safe_mcp_error_digest`) is
    appended as the final positional arg of both templates, so each call site
    keeps its own message wording while sharing the level decision and the
    secret-free redaction.
    """
    digest = format_safe_mcp_error_digest(exc)
    if is_payload_prep_delivery_failure(exc):
        logger.warning(warn_template, *warn_context, digest)
    else:
        logger.error(error_template, *error_context, digest)


class DeviceMCPConfig:
    """MCP Server 配置（符合远端设备接口）"""

    def __init__(
            self,
            server_code: str,
            transport: str = "sse",
            url: Optional[str] = None,
            command: Optional[str] = None,
            args: Optional[List[str]] = None,
            env: Optional[Dict[str, str]] = None,
            headers: Optional[Dict[str, str]] = None,
            timeout_seconds: int = 30,
            enabled: bool = True,
            description: Optional[str] = None,
    ):
        self.server_code = server_code
        self.transport = transport
        self.url = url
        self.command = command
        self.args = args or []
        self.env = env or {}
        self.headers = headers or {}
        self.timeout_seconds = timeout_seconds
        self.enabled = enabled
        self.description = description

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "server_code": self.server_code,
            "description": self.description or "",
            "transport": self.transport,
            "args": self.args,
            "env": self.env,
            "headers": self.headers,
            "timeout_seconds": self.timeout_seconds,
            "enabled": self.enabled,
            # mcporter requires command and url to be string/array, not null
            # Adapter saves null values to config which breaks mcporter validation
            "command": self.command or "",
            "url": self.url or "",
        }
        return result


def is_already_exists_error(e: Exception) -> bool:
    msg = str(e)
    if "409" in msg:
        return True
    if "已存在" in msg:
        return True
    if "already exists" in msg.lower():
        return True
    return False


def convert_to_device_format(
        mcp_data: Dict[str, Any],
        api_key: Optional[str] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        endpoint_env: str = "PROD",
        transport_protocol: Optional[str] = None,
        url_override: Optional[str] = None,
        strict_transport_protocol: bool = False,
) -> DeviceMCPConfig:
    """将 MCP market 数据转换为设备格式"""
    server_code = mcp_data.get("server_code") or mcp_data.get("serverCode")
    description = mcp_data.get("description") or mcp_data.get("name")

    headers = {}
    url_api_key = None
    if api_key and "=" in api_key:
        key_name, key_value = api_key.split("=", 1)
        if key_name.lower() == "authorization":
            url_api_key = (key_name, key_value)
            logger.info("[convert_to_device_format] Will add authorization to URL for LING_XI MCP %s", server_code)
        elif key_name.lower() == "x-ling-auth":
            headers[key_name] = key_value
            logger.info("[convert_to_device_format] Adding header '%s' for LING_XI MCP %s", key_name, server_code)

    if custom_headers:
        headers.update(custom_headers)
        logger.info("[convert_to_device_format] Added %s custom headers for MCP %s", len(custom_headers), server_code)

    run_mode = mcp_data.get("run_mode") or mcp_data.get("runMode", "REMOTE")
    endpoints = mcp_data.get("endpoints", [])
    stdio_configs = mcp_data.get("stdio_configs", []) or mcp_data.get("stdioConfigs", [])

    if isinstance(endpoints, str):
        try:
            endpoints = json.loads(endpoints)
        except json.JSONDecodeError:
            endpoints = []

    if isinstance(stdio_configs, str):
        try:
            stdio_configs = json.loads(stdio_configs)
        except json.JSONDecodeError:
            stdio_configs = []

    if run_mode == "LOCAL" and stdio_configs:
        stdio = stdio_configs[0] if stdio_configs else {}
        config = DeviceMCPConfig(
            server_code=server_code,
            transport="stdio",
            command=stdio.get("command"),
            args=stdio.get("arguments", []),
            env=stdio.get("envVariables", {}),
            headers=headers,
            enabled=True,
            description=description,
        )
        # AC-18: log only server_code — never the full config object (may carry secrets).
        logger.info("[convert_to_device_format] LOCAL mode final config for %s", server_code)
        return config
    else:
        url = None
        transport = "sse"

        if not endpoints and url_override is None:
            raise McpDeliveryReasonError(
                "MISSING_ENDPOINT",
                f"MCP服务器 {server_code} 没有可用的{endpoint_env}环境端点(OFFICE/INTERNET网络)，请检查MCP Center配置",
            )

        if url_override:
            # The Center endpoint may be stale or absent; never let that prevent
            # the Bot from using its explicit endpoint.  Without a Center
            # endpoint there is no Center protocol to read, so preserve the
            # configured/default transport semantics.
            url = url_override
            if transport_protocol:
                transport = "http" if transport_protocol == "STREAMABLE_HTTP" else "sse"
        elif endpoints:
            valid_endpoints = [
                ep for ep in endpoints
                if ep.get("networkType") in ("OFFICE", "INTERNET") and ep.get("env") == endpoint_env
            ]
            if not valid_endpoints:
                raise McpDeliveryReasonError(
                    "MISSING_ENDPOINT",
                    f"MCP服务器 {server_code} 没有可用的{endpoint_env}环境端点(OFFICE/INTERNET网络)，请检查MCP Center配置",
                )

            ep = None
            if transport_protocol:
                for candidate in valid_endpoints:
                    if candidate.get("transportProtocol") == transport_protocol:
                        ep = candidate
                        break
                if ep is None:
                    if strict_transport_protocol:
                        raise McpDeliveryReasonError(
                            "MISSING_ENDPOINT",
                            f"MCP服务器 {server_code} 在{endpoint_env}环境没有可用的 "
                            f"{transport_protocol} 端点",
                        )
                    logger.warning("[convert_to_device_format] User preferred %s not available for %s, falling back to first available endpoint", transport_protocol, server_code)
                    ep = valid_endpoints[0]
            else:
                for candidate in valid_endpoints:
                    if candidate.get("transportProtocol") == "STREAMABLE_HTTP":
                        ep = candidate
                        break
                if ep is None:
                    ep = valid_endpoints[0]

            url = ep.get("url")
            protocol = ep.get("transportProtocol", "SSE")
            transport = "http" if protocol == "STREAMABLE_HTTP" else "sse"

            logger.info("[convert_to_device_format] Selected %s endpoint for %s: %s (protocol=%s)", endpoint_env, server_code, url, protocol)

        if url_override:
            url = url_override

        if url and url_api_key:
            key_name, key_value = url_api_key
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{key_name}={key_value}"
            logger.info("[convert_to_device_format] Added authorization to URL for %s", server_code)

        config = DeviceMCPConfig(
            server_code=server_code,
            transport=transport,
            url=url,
            headers=headers,
            enabled=True,
            description=description,
        )
        # AC-18: log only server_code — never the full config object (may carry secrets).
        logger.info("[convert_to_device_format] REMOTE mode final config for %s", server_code)
        return config
