"""Community ``DeviceAdapterTransport`` backed by BaaS connection discovery.

The community profile owns no container runtime. BaaS does, and its ``/http-info``
contract hides whether a device is backed by ARCA, ACK, Docker, or another
platform. This transport routes by BaaS binding id and never reads
runtime-specific target prefixes or ARCA configuration.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Optional

import httpx
from injector import inject

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasService,
)
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterNotReadyError,
    DeviceAdapterStreamResponse,
    DeviceAdapterTimeoutError,
    DeviceAdapterTransport,
)

logger = get_logger()

_DEFAULT_TIMEOUT = 120.0


def _is_standard_route_missing(response_text: str) -> bool:
    """Recognize FastAPI's exact unmatched-route response, not arbitrary 404s."""

    try:
        payload = json.loads(response_text)
    except (TypeError, ValueError):
        return False
    return payload == {"detail": "Not Found"}


# engine adapter 在 Arca 沙箱已回收/不存在时以 HTTP 500 + 结构化信封回包，这是
# 确定性"无可列任务"而非链路 5xx 故障。按 core/devices/services/README.md 的
# 边界契约，在 transport 边界统一翻译为 provider-neutral 的 DeviceOfflineError，
# 让 cron 聚合及其它 caller 都走 device_unavailable 降级 (WARNING)，避免在
# cron core 硬编码 provider 专属 code、并消除 adapter 5xx 的 ERROR 噪音。
_RUNTIME_SANDBOX_UNAVAILABLE_CODE = "11-50003"
_RUNTIME_SANDBOX_UNAVAILABLE_MESSAGE = "sandbox info not exist"


def is_runtime_sandbox_unavailable_response(response_text: str) -> bool:
    """HTTP 500 信封同时满足 ``success is False``、``code`` 精确为 ``11-50003``、
    ``message`` 含 ``sandbox info not exist`` 才认定沙箱已回收/不存在。

    fail-closed：必须解析出结构化信封且三项全部命中，避免裸子串匹配对无关 500
    响应（响应体恰好含该数字串或片段）误判为下线。
    """

    try:
        payload = json.loads(response_text)
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is not False:
        return False
    if payload.get("code") != _RUNTIME_SANDBOX_UNAVAILABLE_CODE:
        return False
    message = payload.get("message")
    if not isinstance(message, str):
        return False
    return _RUNTIME_SANDBOX_UNAVAILABLE_MESSAGE in message.lower()


def _binding_id(conn_info: dict[str, Any]) -> int:
    raw = conn_info.get("binding_id", conn_info.get("bind_id"))
    if isinstance(raw, bool):
        raise ValueError("BaaS adapter connection requires a valid binding_id")
    try:
        binding_id = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("BaaS adapter connection requires a valid binding_id") from exc
    if binding_id <= 0:
        raise ValueError("BaaS adapter connection requires a valid binding_id")
    return binding_id


def _map_baas_error(exc: BaasServiceError) -> Exception:
    if isinstance(
        exc,
        (
            BaasNoActiveDevicesError,
            BaasNoDevicesFoundError,
            BaasBotNotFoundError,
        ),
    ):
        return DeviceAdapterNotReadyError(
            f"Adapter device is not ready (exc_type={type(exc).__name__})"
        )
    return ValueError(
        f"Failed to resolve adapter connection (exc_type={type(exc).__name__})"
    )


class CommunityDeviceAdapterTransport(DeviceAdapterTransport):
    """Forward engine-adapter requests through BaaS ``/http-info``."""

    @inject
    def __init__(self, baas_service: BaasService) -> None:
        self._baas_service = baas_service

    @staticmethod
    def _invoke_kwargs(
        conn_info: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]],
        params: Optional[dict[str, Any]],
        timeout: float | None,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "bind_id": _binding_id(conn_info),
            "port": int(conn_info.get("engine_port", 20003)),
            "path": path,
            "method": method,
            "json": body,
            "params": params,
            "tenant": conn_info.get("tenant") or None,
            "device_affinity": conn_info.get("device_affinity") or None,
            "device_uuid": conn_info.get("device_uuid") or None,
            "auth_header": "x-proxypass-token",
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        return kwargs

    @staticmethod
    def _map_status_error(exc: httpx.HTTPStatusError) -> Exception:
        status_code = exc.response.status_code
        if status_code == 404:
            return DeviceAdapterEndpointNotFoundError(
                exc.response.text,
                standard_route_missing=_is_standard_route_missing(exc.response.text),
            )
        if status_code == 504:
            return DeviceAdapterTimeoutError(
                f"Adapter returned HTTP 504: {exc.response.text}"
            )
        if status_code == 500 and is_runtime_sandbox_unavailable_response(
            exc.response.text
        ):
            # 下游沙箱已回收/不存在属预期业务态:在 transport 边界翻译为
            # provider-neutral 的 DeviceOfflineError，统一走 device_unavailable
            # 降级 (WARNING) 而非 ERROR + cron_api_failed；其余 5xx/4xx 仍按
            # DeviceAdapterHTTPStatusError 上抛保留可见性。
            return DeviceOfflineError(
                f"Adapter runtime sandbox unavailable: {exc.response.text}"
            )
        return DeviceAdapterHTTPStatusError(status_code, exc.response.text)

    async def invoke(
        self,
        conn_info: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            response = await asyncio.to_thread(
                self._baas_service.invoke_http,
                **self._invoke_kwargs(conn_info, method, path, body, params, timeout),
            )
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Adapter returned a non-object JSON response")
            return result
        except httpx.HTTPStatusError as exc:
            raise self._map_status_error(exc) from exc
        except httpx.RequestError as exc:
            if isinstance(exc, httpx.TimeoutException):
                raise DeviceAdapterTimeoutError(
                    f"Adapter request timed out: {method} {path}"
                ) from None
            raise ValueError(
                f"Failed to connect to adapter (exc_type={type(exc).__name__})"
            ) from None
        except BaasServiceError as exc:
            raise _map_baas_error(exc) from None

    async def invoke_multipart(
        self,
        conn_info: dict[str, Any],
        path: str,
        *,
        files: Mapping[str, tuple[str, bytes, str]],
        data: Mapping[str, str],
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        request_timeout = timeout if timeout is not None else _DEFAULT_TIMEOUT
        request_headers = dict(headers or {})
        if "x-proxypass-token" in request_headers:
            raise ValueError("multipart headers must not override the transport token")
        try:
            info = await asyncio.to_thread(
                self._baas_service.get_http_info,
                bind_id=_binding_id(conn_info),
                port=int(conn_info.get("engine_port", 20003)),
                path=path,
                tenant=conn_info.get("tenant") or None,
                device_affinity=conn_info.get("device_affinity") or None,
                device_uuid=conn_info.get("device_uuid") or None,
            )
            request_headers["x-proxypass-token"] = info.token

            def post() -> httpx.Response:
                with httpx.Client(timeout=request_timeout) as client:
                    return client.post(
                        info.http_url,
                        files=dict(files),
                        data=dict(data),
                        headers=request_headers,
                    )

            response = await asyncio.to_thread(post)
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise ValueError("Adapter returned a non-object JSON response")
            return result
        except httpx.HTTPStatusError as exc:
            raise self._map_status_error(exc) from exc
        except httpx.RequestError as exc:
            if isinstance(exc, httpx.TimeoutException):
                raise DeviceAdapterTimeoutError(
                    f"Adapter request timed out: POST {path}"
                ) from None
            raise ValueError(
                f"Failed to connect to adapter (exc_type={type(exc).__name__})"
            ) from None
        except BaasServiceError as exc:
            raise _map_baas_error(exc) from None

    async def stream(
        self,
        conn_info: dict[str, Any],
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
        *,
        timeout: float | None = None,
    ) -> DeviceAdapterStreamResponse:
        request_timeout = timeout if timeout is not None else _DEFAULT_TIMEOUT
        try:
            info = await asyncio.to_thread(
                self._baas_service.get_http_info,
                bind_id=_binding_id(conn_info),
                port=int(conn_info.get("engine_port", 20003)),
                path=path,
                tenant=conn_info.get("tenant") or None,
                device_affinity=conn_info.get("device_affinity") or None,
                device_uuid=conn_info.get("device_uuid") or None,
            )
            client = httpx.AsyncClient(timeout=request_timeout)
            try:
                request = client.build_request(
                    method=method,
                    url=info.http_url,
                    json=body,
                    params=params,
                    headers={"x-proxypass-token": info.token},
                )
                response = await client.send(request, stream=True)
            except Exception:
                await client.aclose()
                raise
        except httpx.RequestError as exc:
            if isinstance(exc, httpx.TimeoutException):
                raise DeviceAdapterTimeoutError(
                    f"Adapter stream timed out: {method} {path}"
                ) from None
            raise ValueError(
                f"Failed to open adapter stream (exc_type={type(exc).__name__})"
            ) from None
        except BaasServiceError as exc:
            raise _map_baas_error(exc) from None

        closed = False

        async def close() -> None:
            nonlocal closed
            if closed:
                return
            closed = True
            try:
                await response.aclose()
            finally:
                await client.aclose()

        async def stream_body() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
            finally:
                await close()

        logger.info(
            "[CommunityDeviceAdapterTransport] stream opened: %s %s status=%s",
            method,
            path,
            response.status_code,
        )
        return DeviceAdapterStreamResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            body=stream_body(),
            close=close,
        )
