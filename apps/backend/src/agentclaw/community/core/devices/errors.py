"""Device Errors — 设备领域异常定义.

统一异常来源，供 core 层和 api 层使用。
"""

from __future__ import annotations

import re

import httpx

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


#: The BaaS typed signal that the physical provider confirmed the target
#: could not be connected (sandbox stopped/expired while the device entry
#: still reports ACTIVE). Matches the provider's own ``detail.error_code``.
#: Single shared literal for every consumer that classifies this error.
DEAD_DEVICE_ERROR_CODE = "DEVICE_CONNECTION_FAILED"

#: The BaaS typed signal that the physical provider confirmed the target
#: device no longer exists (reclaimed sandbox; the device entry still
#: reports ACTIVE). Same shared-literal contract as the 502 signal above.
DEAD_DEVICE_NOT_FOUND_ERROR_CODE = "DEVICE_NOT_FOUND"

#: The provider's typed dead-device signals on the update seam:
#: positive ``(HTTP status, detail.error_code)`` pairs. Anything else —
#: other status codes, missing codes, malformed bodies, transport errors —
#: stays fatal (fail-closed).
_DEAD_DEVICE_SIGNALS = frozenset(
    {
        (502, DEAD_DEVICE_ERROR_CODE),
        (404, DEAD_DEVICE_NOT_FOUND_ERROR_CODE),
    }
)


def _first_http_status_error(failure: BaseException) -> "httpx.HTTPStatusError | None":
    """Return the first ``httpx.HTTPStatusError`` in the ``__cause__`` chain."""
    node: BaseException | None = failure
    for _ in range(10):
        if isinstance(node, httpx.HTTPStatusError):
            return node
        node = getattr(node, "__cause__", None)
        if node is None:
            return None
    return None


def is_dead_device_failure(failure: BaseException) -> bool:
    """Confirmed BaaS dead-device failure on one physical target (broad).

    Positive-match only (fail-closed): the chain must contain an
    ``httpx.HTTPStatusError`` carrying one of the provider's typed
    dead-device signals — HTTP 502 ``DEVICE_CONNECTION_FAILED`` (target
    could not be connected) or HTTP 404 ``DEVICE_NOT_FOUND`` (target no
    longer exists). Other status codes, cross-paired codes, missing codes,
    non-JSON bodies and transport errors all return False so callers keep
    treating the failure as fatal.
    """
    status_error = _first_http_status_error(failure)
    if status_error is None:
        return False
    return (
        status_error.response.status_code,
        safe_baas_error_code(failure),
    ) in _DEAD_DEVICE_SIGNALS


def is_dead_device_connection_failure(failure: BaseException) -> bool:
    """Confirmed BaaS dead-device connection loss on one physical target.

    Positive-match only (fail-closed): the chain must contain an
    ``httpx.HTTPStatusError`` with HTTP status 502 whose body carries
    ``detail.error_code == "DEVICE_CONNECTION_FAILED"``. Missing status,
    other status codes, transport errors, or unknown/empty error codes all
    return False so callers keep treating the failure as fatal.
    """
    status_error = _first_http_status_error(failure)
    return (
        status_error is not None
        and status_error.response.status_code == 502
        and safe_baas_error_code(failure) == DEAD_DEVICE_ERROR_CODE
    )


def batch_all_dead_device_connection_failures(failure: BaseException) -> bool:
    """Typed batch verdict: every device in the failed batch was a confirmed
    dead-device connection loss.

    Walks the ``__cause__`` chain and returns True only when some node
    carries ``all_dead_device_connection_failures`` — the structured verdict
    the batch updater attaches to its summary exception. Transport wrappers
    that re-raise a new exception type still expose the verdict through the
    preserved cause chain; anything without the verdict stays False
    (fail-closed).
    """
    node: BaseException | None = failure
    for _ in range(10):
        if bool(getattr(node, "all_dead_device_connection_failures", False)):
            return True
        node = getattr(node, "__cause__", None)
        if node is None:
            break
    return False


def batch_all_dead_device_failures(failure: BaseException) -> bool:
    """Typed batch verdict (broad): every device in the failed batch was a
    confirmed dead-device failure.

    Walks the ``__cause__`` chain like
    :func:`batch_all_dead_device_connection_failures`, but reads the broad
    ``all_dead_device_failures`` verdict the batch updater attaches to its
    summary exception — every failed device is either a confirmed 502
    ``DEVICE_CONNECTION_FAILED`` or a confirmed 404 ``DEVICE_NOT_FOUND``.
    Transport wrappers that re-raise a new exception type still expose the
    verdict through the preserved cause chain; anything without the verdict
    stays False (fail-closed).
    """
    node: BaseException | None = failure
    for _ in range(10):
        if bool(getattr(node, "all_dead_device_failures", False)):
            return True
        node = getattr(node, "__cause__", None)
        if node is None:
            break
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
