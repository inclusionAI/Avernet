"""DeviceContext — DeviceContextResolver 的 typed 出口。

全仓唯一 provider 解析结果的数据契约。下游 dispatcher 用 ``provider``
选 plugin 实例,plugin 用 ``conn_info`` dict 拨号。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

from agentclaw.community.core.ports.runtime_binding import RuntimeBindingTarget

ProviderType = Literal["arca", "baas", "teclaw", "local"]


@dataclass(frozen=True)
class DeviceContext:
    """容器访问上下文 — DeviceContextResolver 的 typed 出口。

    分流 caller 和 plugin 之间的数据契约:
    - dispatcher 用 ``(provider, bot_type)`` 选 plugin 实例(本期新增 bot_type 维度,
      原因见 docs/superpowers/specs/2026-06-17-baas-transport-bot-type-strategy-design.md)
    - plugin 用 ``conn_info`` 拨号(各 provider 字段子集不同,本期保 dict)

    Fields:
        provider: 来自 ``ac_entity_device_binding.device_provider`` 的事实值
        conn_info: 拨号字段(命名经 resolver 对齐)
        binding_id: 来自 binding 表
        bot_id: caller 透传。两条入口都必填 — ``resolve_for_bot`` 入参自带,
            ``resolve_for_binding`` 由 caller 显式 kwarg 传(downstream
            ``_build_binding_ctx`` 真用它去 bot_repo 做 owner 校验)。
        user_id: caller 透传(操作者身份;非 owner 时通过权限校验)
        bot_type: ``ac_bots.bot_type`` 字段值(``"desktop"`` / ``"personal"`` /
            ``"service"`` 等),resolver 内部从 ``bot_repo`` 拿。dispatcher 用
            ``(provider, bot_type)`` 二维分流(本期 baas 内部按 bot_type 二次分,
            desktop 走自拼 URL,其他走 invoke_http)。数据未知时为 ``""``。
    """
    provider: ProviderType
    conn_info: dict[str, Any]
    binding_id: int
    bot_id: str
    user_id: str
    bot_type: str = ""  # Task 1 默认 "" — Task 2 后 resolver 内部 bot_repo 注入真值
    device_id: str | None = None


class BotNotFoundError(RuntimeError):
    """bot_id 不存在,或 caller 无权访问该 bot。"""


class DeviceNotBoundError(RuntimeError):
    """bot 存在但无 active binding(未 apply / 已 release)。"""


class UnknownProviderError(RuntimeError):
    """binding.device_provider 是 resolver 不认识的值。

    不应在生产中发生 — 触发即说明 binding 表数据异常。
    """


class ConnInfoBuildError(RuntimeError):
    """ConnInfoBuilder 调底层(baas /http-info、arca proxy 等)失败。"""


class DeviceOfflineError(ConnInfoBuildError):
    """The provider confirms that the current device is offline."""


class BotRuntimeUnavailableError(DeviceOfflineError):
    """The provider has no bot record at all (released, expired or unpublished).

    Unlike a transient offline device this is an expected lifecycle state of the
    resource the caller is addressing, so the public surface answers 409 (see
    ``ENVELOPE_ERRORS`` in ``adapters/http/openapi_v1/responses.py``) instead
    of counting it as an upstream 502 outage. Remains a ``DeviceOfflineError``
    subclass so every internal ``except DeviceOfflineError`` handler keeps
    treating the binding as not currently dialable.
    """


# Structured device-offline markers carried in BaaS error envelopes
# (``detail.error`` / ``detail.error_code``). Their presence proves the target
# device cannot answer, so retrying within a transient startup window only
# multiplies doomed device writes.
DEVICE_OFFLINE_RESPONSE_MARKERS: tuple[str, ...] = (
    "MACHINE_OFFLINE",
    "MACHINE_NOT_CONNECTED",
    "MACHINE_NOT_FOUND",
    "INSTANCE_NOT_ASSIGNED",
    "DEVICE_OFFLINE",
)


def is_no_active_devices_response(response: Any) -> bool:
    """``404 NO_ACTIVE_DEVICES`` = bot currently has no active devices (steady state).

    Unlike ``503 NO_ACTIVE_DEVICES`` during the startup window (which transient
    retry loops still absorb), 404 means the device is offline and retrying will
    not succeed.
    """
    status_code = getattr(response, "status_code", None)
    text = getattr(response, "text", "") or ""
    return status_code == 404 and "NO_ACTIVE_DEVICES" in text


def is_device_offline_response(response: Any) -> bool:
    """Return True for a non-2xx envelope identifying an offline machine/device."""
    status_code = getattr(response, "status_code", None)
    if status_code is not None and 200 <= status_code < 300:
        return False
    text = getattr(response, "text", "") or ""
    return any(marker in text for marker in DEVICE_OFFLINE_RESPONSE_MARKERS)


def is_structured_offline_response(response: Any) -> bool:
    """Return True when a BaaS HTTP response confirms the target device is offline."""
    return is_no_active_devices_response(response) or is_device_offline_response(response)


class DeviceConnectionUnavailableError(ConnInfoBuildError):
    """A transient provider connection failure with unknown device state."""


class RuntimeBindingChangedError(DeviceConnectionUnavailableError):
    """A caller's expected Runtime binding changed before a device request."""


_EXPECTED_RUNTIME_BINDING: ContextVar[RuntimeBindingTarget | None] = ContextVar(
    "expected_runtime_binding", default=None
)


@contextmanager
def expect_runtime_binding(target: RuntimeBindingTarget) -> Iterator[None]:
    """Keep one operation on the device whose receipt it can acknowledge."""
    token = _EXPECTED_RUNTIME_BINDING.set(target)
    try:
        yield
    finally:
        _EXPECTED_RUNTIME_BINDING.reset(token)


def expected_runtime_binding(bot_id: str, user_id: str) -> RuntimeBindingTarget | None:
    expected = _EXPECTED_RUNTIME_BINDING.get()
    if expected is not None and bot_id == expected.bot_id and user_id in (
        expected.owner_id, expected.entity_id
    ):
        return expected
    return None


def verify_runtime_binding(
    *, bot_id: str, user_id: str, binding_id: int, device_id: str | None,
) -> None:
    expected = expected_runtime_binding(bot_id, user_id)
    if expected is None:
        return
    if binding_id != expected.binding_id or (
        expected.device_id is not None and device_id != expected.device_id
    ):
        raise RuntimeBindingChangedError("Bot Runtime binding changed before delivery")
