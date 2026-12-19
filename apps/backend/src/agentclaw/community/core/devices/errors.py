"""Device Errors — 设备领域异常定义.

统一异常来源，供 core 层和 api 层使用。
"""

from __future__ import annotations

import re

import httpx

#: BaaS ``detail.error_code`` emitted on HTTP 502 when a physical sandbox is gone.
BAAS_DEAD_DEVICE_ERROR_CODE = "DEVICE_CONNECTION_FAILED"

#: Machine-readable BaaS ``detail.error_code`` tokens safe to log. BaaS error
#: payloads can echo submitted rule values, so logs keep only this structured
#: token — never the response body or free-form exception text.
_BAAS_ERROR_CODE_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def safe_baas_error_code(failure: BaseException) -> str:
    """Return sanitized BaaS ``detail.error_code`` from an exception chain, or ``""``."""
    cause: BaseException | None = failure
    for _ in range(10):
        if isinstance(cause, httpx.HTTPStatusError):
            try:
                detail = (cause.response.json() or {}).get("detail")
                if isinstance(detail, dict):
                    code = str(detail.get("error_code") or "")
                    if _BAAS_ERROR_CODE_PATTERN.fullmatch(code):
                        return code
            except Exception:
                return ""
            return ""
        cause = getattr(cause, "__cause__", None)
        if cause is None:
            return ""
    return ""


def is_dead_device_connection_failure(failure: BaseException) -> bool:
    """Return True only when the exception chain confirms dead-device 502 loss.

    Aggregated exceptions (batch device fan-out or multi-binding refresh) may
    attach a boolean ``all_dead_device_connection_failures`` verdict so mixed
    batches (for example one dead device plus one HTTP 500) are never
    misclassified as dead-device-only.
    """
    cause: BaseException | None = failure
    for _ in range(10):
        verdict = getattr(cause, "all_dead_device_connection_failures", None)
        if isinstance(verdict, bool):
            return verdict
        if isinstance(cause, httpx.HTTPStatusError):
            return (
                getattr(cause.response, "status_code", None) == 502
                and safe_baas_error_code(cause) == BAAS_DEAD_DEVICE_ERROR_CODE
            )
        cause = getattr(cause, "__cause__", None)
        if cause is None:
            return False
    return False



class DeviceServiceError(Exception):
    """设备服务错误基类 — 供 DeviceService 及其子类使用。

    HTTP 设备路由统一 ``except DeviceServiceError`` 返回结构化错误，
    因此设备生命周期相关异常都挂在这棵树下。
    """
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class DeviceHeaderUpdateFailure(DeviceServiceError):
    """A provider attempted an outbound-header update on this physical target."""

    def __init__(self, message: str, *, sandbox_id: str) -> None:
        super().__init__(message)
        self.sandbox_id = sandbox_id


class DeviceUnavailableError(DeviceServiceError):
    """The provider confirmed that the requested connection target is unavailable."""


class DeviceReleaseError(DeviceServiceError):
    """设备释放错误"""


class DeviceExecShellError(DeviceServiceError):
    """脚本执行错误"""


class DeviceAllocateError(Exception):
    """设备分配错误"""
    def __init__(self, message: str) -> None:
        super().__init__(message)


class AideskDirectoryError(DeviceAllocateError):
    """aidesk目录错误"""
    def __init__(self, message: str):
        super().__init__(message)


class ResourceInsufficientError(DeviceAllocateError):
    """资源不足错误"""
    def __init__(self, message: str):
        super().__init__(message)


class DeviceDomainError(Exception):
    """设备领域错误基类"""
    pass


class DeviceNotFoundError(DeviceDomainError):
    """设备不存在"""
    pass


class InvalidDeviceStatusError(DeviceDomainError):
    """设备状态无效"""
    pass


class DeviceAlreadyExistsError(DeviceDomainError):
    """单设备模式下已有设备"""
    pass


class DeviceLimitExceededError(DeviceDomainError):
    """超过设备数量上限"""
    pass


class DeviceFileSystemReadOnlyError(Exception):
    """The target device explicitly reported a read-only filesystem."""
