"""BaaS 设备 header 更新的错误分类与批量失败隔离契约.

The typed ``BaasBotNotFoundError`` (the structured 404 BOT_NOT_FOUND contract)
must pass through ``update`` un-wrapped so token hot-update callers can treat
it as a non-retryable skip, while every other failure keeps the generic
``BaasDeviceHeaderUpdateError`` wrapping.

当逻辑 Bot 名下存在已销毁/断连的物理设备(HTTP 502 ``DEVICE_CONNECTION_FAILED``)或
已被 provider 确认删除的设备(HTTP 404 ``DEVICE_NOT_FOUND``)时,
单个失联物理设备不应中断整批扇出循环。本文件锁定:
1. 单设备失败不阻断同 bot 其余存活设备的更新;
2. 任何批次失败(包括纯 502 ``DEVICE_CONNECTION_FAILED`` 批次)一律保持 ERROR——
   BaaS 的 502 也覆盖存活沙箱的网络断连, 降级会造成监控盲区;
   唯一例外: 全部失败均为 confirmed 404 ``DEVICE_NOT_FOUND``(设备已被 provider 确认
   删除, 每轮重放的 known-permanent 状态)的批次降为 WARNING, 混入任何其他失败仍 ERROR;
3. 失败仍原样抛出(上游 binding 收集 / 响应 500 可重试契约与 cause 链不变);
4. ``active_only=True`` 只更新 ACTIVE 物理设备, 非活跃历史设备被跳过.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from agentclaw.community.core.devices.errors import DeviceServiceError
from agentclaw.community.core.devices.models import AllocatedDevice
from agentclaw.community.core.devices.services import baas_device_header_updater
from agentclaw.community.core.devices.services.baas_device_header_updater import (
    BaasDeviceHeaderUpdateError,
    BaasDeviceHeaderUpdater,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasServiceError,
)


def _make_updater(baas_service: MagicMock) -> BaasDeviceHeaderUpdater:
    return BaasDeviceHeaderUpdater(
        baas_service,
        bot_query=None,
        template_service=None,
        secret_resolver=None,
        theta_master_key_secret="",
    )


def _typed_error_device() -> AllocatedDevice:
    return AllocatedDevice(
        device_id="BOT-xyz",
        device_provider="baas",
        device_props={
            "bolt_id": "bot-1",
            "entity_id": "owner-1",
            "engine_type": "openclaw",
        },
    )


def _dead_connection_failure(
    rule_echo: str = "sensitive-test-rule-value",
) -> BaasServiceError:
    """Production-shaped dead-device failure: BaasServiceError ← HTTPStatusError.

    The BaaS body embeds the **rule value** echo, so it doubles as the COSEC
    tripwire: nothing derived from ``str(exc)`` may reach the logs.
    """
    body = (
        '{"detail":{"error_code":"DEVICE_CONNECTION_FAILED",'
        f'"message":"Physical provider not connected: {rule_echo}"}}'
    )
    request = httpx.Request(
        "PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule"
    )
    response = MagicMock()
    response.status_code = 502
    response.text = body
    response.json.return_value = {
        "detail": {
            "error_code": "DEVICE_CONNECTION_FAILED",
            "message": f"Physical provider not connected: {rule_echo}",
        }
    }
    try:
        raise httpx.HTTPStatusError("502 error", request=request, response=response)
    except httpx.HTTPStatusError as exc:
        failure = BaasServiceError(f"BaaS API error: 502 - {body}")
        failure.__cause__ = exc
        return failure


def _absent_device_failure(
    rule_echo: str = "sensitive-test-rule-value",
) -> BaasServiceError:
    """Production-shaped confirmed-absence failure: 404 DEVICE_NOT_FOUND.

    Mirrors :func:`_dead_connection_failure` (including the rule-value echo as
    a COSEC tripwire: nothing derived from ``str(exc)`` may reach the logs).
    """
    body = (
        '{"detail":{"error_code":"DEVICE_NOT_FOUND",'
        f'"message":"Physical device not found: {rule_echo}"}}'
    )
    request = httpx.Request(
        "PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule"
    )
    response = MagicMock()
    response.status_code = 404
    response.text = body
    response.json.return_value = {
        "detail": {
            "error_code": "DEVICE_NOT_FOUND",
            "message": f"Physical device not found: {rule_echo}",
        }
    }
    try:
        raise httpx.HTTPStatusError("404 error", request=request, response=response)
    except httpx.HTTPStatusError as exc:
        failure = BaasServiceError(f"BaaS API error: 404 - {body}")
        failure.__cause__ = exc
        return failure


def _device() -> AllocatedDevice:
    return AllocatedDevice(
        device_id="BOT-TEST-1",
        device_provider="baas",
        device_props={},
    )


def _updater() -> tuple[BaasDeviceHeaderUpdater, MagicMock]:
    baas = MagicMock()
    baas._build_outbound_operation_rule.return_value = MagicMock(name="outbound_rule")
    updater = BaasDeviceHeaderUpdater(baas)
    return updater, baas


def _devices(*paas_ids: str, status: str = "ACTIVE") -> list[dict]:
    return [
        {
            "device_uuid": f"uuid-{index}",
            "provider_device_id": paas_id,
            "status": status,
        }
        for index, paas_id in enumerate(paas_ids)
    ]


@pytest.mark.unit
class TestBaasDeviceHeaderUpdaterErrorClassification:
    def test_deleted_bot_typed_error_passes_through_unwrapped(self):
        """A structured BOT_NOT_FOUND 404 stays typed: the updater logs at
        INFO and re-raises BaasBotNotFoundError as-is instead of wrapping
        it into the generic header-update failure."""
        baas = MagicMock()
        baas._build_outbound_operation_rule.return_value = object()
        baas.list_devices_by_bot_uuid.side_effect = BaasBotNotFoundError(
            "BaaS bot not found: BOT-xyz"
        )
        updater = _make_updater(baas)

        with patch(
            "agentclaw.community.core.devices.services.baas_device_header_updater.logger"
        ) as spy:
            with pytest.raises(BaasBotNotFoundError) as raised:
                updater.update(
                    device=_typed_error_device(),
                    agent_pass_token="token",
                    agent_code="",
                    active_only=True,
                )

        assert type(raised.value) is BaasBotNotFoundError
        assert not isinstance(raised.value, BaasDeviceHeaderUpdateError)
        info_messages = [str(c.args[0]) for c in spy.info.call_args_list if c.args]
        assert any("BaaS bot not found" in msg for msg in info_messages), (
            "BOT_NOT_FOUND 404 should log at INFO"
        )
        assert not spy.error.called, "BOT_NOT_FOUND 404 must NOT log at ERROR"

    def test_bare_baas_service_error_wraps_as_device_service_error(self):
        """A bare BaasServiceError (non-BOT_NOT_FOUND superclass raised by
        list_devices_by_bot_uuid) keeps the generic DeviceServiceError /
        BaasDeviceHeaderUpdateError wrapping and ERROR logging."""
        baas = MagicMock()
        baas._build_outbound_operation_rule.return_value = object()
        baas.list_devices_by_bot_uuid.side_effect = BaasServiceError(
            "BaaS API error: 502 Bad Gateway"
        )
        updater = _make_updater(baas)

        with patch(
            "agentclaw.community.core.devices.services.baas_device_header_updater.logger"
        ) as spy:
            with pytest.raises(DeviceServiceError) as raised:
                updater.update(
                    device=_typed_error_device(),
                    agent_pass_token="token",
                    agent_code="",
                    active_only=True,
                )

        assert isinstance(raised.value, BaasDeviceHeaderUpdateError)
        assert not isinstance(raised.value, BaasBotNotFoundError)
        assert "502 Bad Gateway" in str(raised.value)
        assert spy.error.called, "non-404 BaasServiceError must log at ERROR"

    def test_other_http_failure_keeps_generic_wrapping(self):
        """A non-BOT_NOT_FOUND HTTP failure keeps the existing generic
        BaasDeviceHeaderUpdateError contract."""
        request = httpx.Request("GET", "http://baas.test/api/v1/bots/BOT-xyz/devices")
        response = httpx.Response(500, request=request, text="Internal Server Error")
        baas = MagicMock()
        baas._build_outbound_operation_rule.return_value = object()
        baas.list_devices_by_bot_uuid.side_effect = httpx.HTTPStatusError(
            "500", request=request, response=response
        )
        updater = _make_updater(baas)

        with pytest.raises(BaasDeviceHeaderUpdateError) as raised:
            updater.update(
                device=_typed_error_device(),
                agent_pass_token="token",
                agent_code="",
                active_only=True,
            )

        assert "500" in str(raised.value)
        assert not isinstance(raised.value, BaasBotNotFoundError)


@pytest.mark.unit
class TestBaasDeviceHeaderUpdaterBatchFailures:
    def test_partial_failure_updates_remaining_devices(self, monkeypatch):
        """死设备失败后, 同批存活设备仍必须被更新(反例: 活设备拿不到新 token)。

        既有对外契约保持不变: 批内存在失败时 update() 仍抛出, 上游按 binding 收集并
        维持可重试响应; 这里只要求循环不被首台失败阻断。
        """
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD@0", "LIVE@1")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),  # 第一台失联(死 sandbox), 被 _update_physical_device 包装
            True,  # 第二台存活
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError):
            updater.update(device=_device())

        # 循环未被第一台失败阻断: 两台都被尝试, 存活台完成热更。
        assert baas.update_device_outbound_rule.call_count == 2
        assert baas.update_device_outbound_rule.call_args_list[1].args[0] == "LIVE@1"

    def test_partial_failure_raises_with_single_error_summary(self, monkeypatch):
        """批次内有失败仍抛出(上游 500 可重试契约不变), 失败明细收敛为一行 ERROR。"""
        from agentclaw.community.core.devices.errors import DeviceHeaderUpdateFailure
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD@0", "LIVE@1")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),
            True,
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        message = str(excinfo.value)
        assert "DEAD@0" in message
        assert "1/2" in message
        # 存活设备在失败设备之后仍被完成更新(见第一个用例), 汇总只列失败侧。
        assert "LIVE@1" not in message
        # cause 链保留: 第一台失败的 sandbox_id 可用于上游观测。
        origin = excinfo.value.__cause__
        assert isinstance(origin, DeviceHeaderUpdateFailure)
        assert origin.sandbox_id == "DEAD@0"

        # 502 DEVICE_CONNECTION_FAILED 同样保持 ERROR, 不降级为 WARNING。
        test_logger.warning.assert_not_called()
        failure_errors = [
            call
            for call in test_logger.error.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_errors) == 1
        logged = " ".join(str(arg) for arg in failure_errors[0].args)
        assert "DEAD@0" in logged
        assert "DEVICE_CONNECTION_FAILED" in logged
        assert "failed=1" in logged and "updated=1" in logged
        # COSEC: 批次汇总只允许结构化 error_code, 不携带响应体/异常文本回显。
        assert "sensitive-test-rule-value" not in logged
        assert "Physical provider not connected" not in logged

    def test_all_devices_failed_raises_with_summary(self, monkeypatch):
        """全部设备失败时仍抛出, 汇总消息包含每台设备的原因摘要(保持 ERROR)。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD-A@0", "DEAD-B@1")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),
            _dead_connection_failure(),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        message = str(excinfo.value)
        assert "DEAD-A@0" in message and "DEAD-B@1" in message
        test_logger.warning.assert_not_called()
        failure_errors = [
            call
            for call in test_logger.error.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_errors) == 1

    def test_success_path_is_unchanged(self, monkeypatch):
        """全部成功: 返回结构、既有 INFO 不变, 无任何 warning/error。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("A@0", "B@1")
        baas.update_device_outbound_rule.return_value = True

        result = updater.update(device=_device())

        assert result == [
            {"device_uuid": "uuid-0", "paas_device_id": "A@0"},
            {"device_uuid": "uuid-1", "paas_device_id": "B@1"},
        ]
        test_logger.error.assert_not_called()
        test_logger.warning.assert_not_called()
        assert "Device updated" in " ".join(
            str(call) for call in test_logger.info.call_args_list
        )

    def test_single_device_mode_502_failure_logs_error(self, monkeypatch):
        """单设备模式(device_uuid 定向)502 死设备失败必须记 ERROR 并保持抛出语义。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.get_device_by_uuid.return_value = {
            "device_uuid": "uuid-x",
            "provider_device_id": "SOLO@0",
            "status": "ACTIVE",
        }
        baas.update_device_outbound_rule.side_effect = _dead_connection_failure()

        device = AllocatedDevice(
            device_id="BOT-TEST-1",
            device_provider="baas",
            device_props={"device_uuid": "uuid-x"},
        )
        with pytest.raises(BaasDeviceHeaderUpdateError):
            updater.update(device=device)

        test_logger.warning.assert_not_called()
        assert any(
            call.args and "BaaS API error" in str(call.args[0])
            for call in test_logger.error.call_args_list
        )

    def test_mixed_batch_dead_device_and_500_logs_error(self, monkeypatch):
        """混合批次(1 台 502 死设备 + 1 台 500 故障)保持 ERROR, 两个失败都进汇总。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        def _http_500() -> BaasServiceError:
            body = '{"detail":{"error_code":"INTERNAL_ERROR","message":"boom"}}'
            request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
            response = MagicMock()
            response.status_code = 500
            response.text = body
            response.json.return_value = {
                "detail": {"error_code": "INTERNAL_ERROR", "message": "boom"}
            }
            try:
                raise httpx.HTTPStatusError("500 error", request=request, response=response)
            except httpx.HTTPStatusError as exc:
                failure = BaasServiceError(f"BaaS API error: 500 - {body}")
                failure.__cause__ = exc
                return failure

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD@0", "BROKEN@1", "LIVE@2")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),
            _http_500(),
            True,
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert baas.update_device_outbound_rule.call_count == 3
        assert "DEAD@0" in str(excinfo.value) and "BROKEN@1" in str(excinfo.value)
        test_logger.warning.assert_not_called()
        failure_errors = [
            call
            for call in test_logger.error.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_errors) == 1
        logged = " ".join(str(arg) for arg in failure_errors[0].args)
        assert "DEVICE_CONNECTION_FAILED" in logged
        assert "INTERNAL_ERROR" in logged

    @pytest.mark.parametrize(
        "exc_factory",
        [
            lambda: httpx.ConnectError("connection refused"),
            lambda: RuntimeError("unexpected failure"),
        ],
    )
    def test_batch_non_dead_exceptions_log_error(self, monkeypatch, exc_factory):
        """批次中出现传输异常或非预期异常时必须记 ERROR。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("BROKEN@0")
        baas.update_device_outbound_rule.side_effect = exc_factory()

        with pytest.raises(BaasDeviceHeaderUpdateError):
            updater.update(device=_device())

        assert any(
            call.args and "device_batch_failures" in str(call.args[0])
            for call in test_logger.error.call_args_list
        )
        assert not any(
            call.args and "device_batch_failures" in str(call.args[0])
            for call in test_logger.warning.call_args_list
        )

    def test_list_devices_error_logs_error_at_outer_catch(self, monkeypatch):
        """list_devices_by_bot_uuid 失败必须在外层 catch 记录 ERROR。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.side_effect = RuntimeError("baas list failed")

        with pytest.raises(BaasDeviceHeaderUpdateError):
            updater.update(device=_device())

        assert any(
            call.args and "BaaS API error" in str(call.args[0])
            for call in test_logger.error.call_args_list
        )
        test_logger.warning.assert_not_called()

    def test_single_device_403_logs_error(self, monkeypatch):
        """单设备模式遇到 HTTP 403 鉴权失败必须记录 ERROR。"""
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
        response = MagicMock()
        response.status_code = 403
        response.text = '{"detail":{"error_code":"FORBIDDEN"}}'
        response.json.return_value = {"detail": {"error_code": "FORBIDDEN"}}
        http_err = httpx.HTTPStatusError("403 error", request=request, response=response)
        baas_err = BaasServiceError("BaaS API error: 403")
        baas_err.__cause__ = http_err

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.get_device_by_uuid.return_value = {
            "device_uuid": "uuid-x",
            "provider_device_id": "SOLO@0",
            "status": "ACTIVE",
        }
        baas.update_device_outbound_rule.side_effect = baas_err

        device = AllocatedDevice(
            device_id="BOT-TEST-1",
            device_provider="baas",
            device_props={"device_uuid": "uuid-x"},
        )
        with pytest.raises(BaasDeviceHeaderUpdateError):
            updater.update(device=device)

        assert any(
            call.args and "BaaS API error" in str(call.args[0])
            for call in test_logger.error.call_args_list
        )
        test_logger.warning.assert_not_called()


@pytest.mark.unit
class TestBaasDeviceHeaderUpdaterActiveOnlyFilter:
    """active_only=True 跳过 BaaS 返回的非活跃历史设备(DESTROYED/FAILED/INACTIVE)."""

    def test_active_only_skips_non_active_devices_in_batch_mode(self, monkeypatch):
        """批量模式: 只更新 ACTIVE 设备, DESTROYED/FAILED/INACTIVE 一律跳过。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = [
            {"device_uuid": "uuid-live", "provider_device_id": "LIVE@0", "status": "ACTIVE"},
            {"device_uuid": "uuid-gone", "provider_device_id": "GONE@1", "status": "DESTROYED"},
            {"device_uuid": "uuid-bad", "provider_device_id": "BAD@2", "status": "FAILED"},
            {"device_uuid": "uuid-off", "provider_device_id": "OFF@3", "status": "INACTIVE"},
        ]
        baas.update_device_outbound_rule.return_value = True

        result = updater.update(device=_device(), active_only=True)

        attempted = [call.args[0] for call in baas.update_device_outbound_rule.call_args_list]
        assert attempted == ["LIVE@0"]
        assert result == [{"device_uuid": "uuid-live", "paas_device_id": "LIVE@0"}]
        # 批量模式在过滤阶段静默丢弃非活跃设备, 不产生任何 warning/error。
        test_logger.error.assert_not_called()
        test_logger.warning.assert_not_called()

    def test_batch_mode_without_active_only_attempts_every_device(self, monkeypatch):
        """反例校验: 默认(active_only=False)仍尝试全部设备, 证明过滤由 active_only 驱动。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = [
            {"device_uuid": "uuid-live", "provider_device_id": "LIVE@0", "status": "ACTIVE"},
            {"device_uuid": "uuid-gone", "provider_device_id": "GONE@1", "status": "DESTROYED"},
        ]
        baas.update_device_outbound_rule.return_value = True

        result = updater.update(device=_device(), active_only=False)

        attempted = [call.args[0] for call in baas.update_device_outbound_rule.call_args_list]
        assert attempted == ["LIVE@0", "GONE@1"]
        assert len(result) == 2

    def test_active_only_skips_non_active_device_in_single_device_mode(self, monkeypatch):
        """单设备模式: 目标设备非 ACTIVE 时跳过, 不发起 outbound-rule 更新。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.get_device_by_uuid.return_value = {
            "device_uuid": "uuid-x",
            "provider_device_id": "SOLO@0",
            "status": "DESTROYED",
        }

        device = AllocatedDevice(
            device_id="BOT-TEST-1",
            device_provider="baas",
            device_props={"device_uuid": "uuid-x"},
        )
        result = updater.update(device=device, active_only=True)

        assert result == []
        baas.update_device_outbound_rule.assert_not_called()
        assert any(
            call.args and "Skip non-active device" in str(call.args[0])
            for call in test_logger.info.call_args_list
        )


def _http_status_failure(
    status_code: int,
    error_code: str | None,
    *,
    json_body: bool = True,
) -> BaasServiceError:
    """Build a production-shaped BaasServiceError chained from one HTTPStatusError."""
    request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
    response = MagicMock()
    response.status_code = status_code
    if json_body:
        if error_code is not None:
            body = (
                '{"detail":{"error_code":"' + error_code + '",'
                '"message":"provider said no: rule-echo"}}'
            )
        else:
            body = '{"detail":{"message":"provider said no: rule-echo"}}'

        detail = (
            {"error_code": error_code, "message": "provider said no: rule-echo"}
            if error_code is not None
            else {"message": "provider said no: rule-echo"}
        )
        response.json.return_value = {"detail": detail}
    else:
        # Bare gateway-style 502 body that does not parse as JSON.
        body = "<html>502 Bad Gateway</html>"
        response.json.side_effect = ValueError("not json")
    response.text = body
    try:
        raise httpx.HTTPStatusError(f"{status_code} error", request=request, response=response)
    except httpx.HTTPStatusError as exc:
        failure = BaasServiceError(f"BaaS API error: {status_code} - {body}")
        failure.__cause__ = exc
        return failure


@pytest.mark.unit
class TestDeadDeviceConnectionClassifier:
    """Positive-match (fail-closed) classifier for BaaS dead-device 502s."""

    def test_confirmed_dead_502_matches(self):
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        assert is_dead_device_connection_failure(_dead_connection_failure()) is True

    def test_502_with_other_error_code_is_not_dead(self):
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        assert (
            is_dead_device_connection_failure(_http_status_failure(502, "INTERNAL_ERROR"))
            is False
        )

    def test_404_device_not_found_is_not_dead(self):
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        assert (
            is_dead_device_connection_failure(_http_status_failure(404, "DEVICE_NOT_FOUND"))
            is False
        )

    def test_502_without_json_body_is_not_dead_fail_closed(self):
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        # A bare gateway 502 page carries no typed provider signal; it must
        # stay fatal rather than be skipped (fail-closed).
        assert (
            is_dead_device_connection_failure(_http_status_failure(502, None, json_body=False))
            is False
        )

    def test_transport_error_is_not_dead(self):
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        try:
            raise httpx.ConnectError("connection refused")
        except httpx.ConnectError as exc:
            assert is_dead_device_connection_failure(exc) is False


@pytest.mark.unit
class TestAbsentDeviceClassifier:
    """Positive-match (fail-closed) classifier for confirmed 404 absences."""

    def test_confirmed_absent_404_matches(self):
        from agentclaw.community.core.devices.errors import is_absent_device_failure

        assert is_absent_device_failure(_absent_device_failure()) is True

    def test_502_with_absent_code_is_not_absence(self):
        """状态码与码必须同时匹配: 502 携带 DEVICE_NOT_FOUND 的错位组合不豁免。"""
        from agentclaw.community.core.devices.errors import is_absent_device_failure

        assert (
            is_absent_device_failure(_http_status_failure(502, "DEVICE_NOT_FOUND"))
            is False
        )

    def test_404_with_routing_code_is_not_absence(self):
        """routing/BOT 级 404 不是物理设备缺失证明, 必须保持 fatal(fail-closed)。"""
        from agentclaw.community.core.devices.errors import is_absent_device_failure

        assert (
            is_absent_device_failure(_http_status_failure(404, "BOT_NOT_FOUND"))
            is False
        )

    def test_404_without_json_body_is_not_absence_fail_closed(self):
        from agentclaw.community.core.devices.errors import is_absent_device_failure

        # A bare 404 page carries no typed provider signal; it must stay
        # fatal rather than be skipped (fail-closed).
        assert (
            is_absent_device_failure(_http_status_failure(404, None, json_body=False))
            is False
        )

    def test_transport_error_is_not_absence(self):
        from agentclaw.community.core.devices.errors import is_absent_device_failure

        try:
            raise httpx.ConnectError("connection refused")
        except httpx.ConnectError as exc:
            assert is_absent_device_failure(exc) is False

    def test_absent_failure_is_not_a_dead_connection(self):
        """两分类器互斥: 404 缺失不得命中 502 断连分类(既有契约不回归)。"""
        from agentclaw.community.core.devices.errors import (
            is_dead_device_connection_failure,
        )

        assert is_dead_device_connection_failure(_absent_device_failure()) is False


@pytest.mark.unit
class TestDeadDeviceBatchVerdict:
    """Typed batch verdict: every failed device confirmed dead → skippable."""

    def test_all_dead_batch_carries_typed_verdict(self, monkeypatch):
        """两台设备均为 confirmed dead-502 → 批摘要异常与包装层都带 verdict True。"""
        from agentclaw.community.core.devices.errors import (
            batch_all_dead_device_connection_failures,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD-A@0", "DEAD-B@1")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),
            _dead_connection_failure(),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert excinfo.value.all_dead_device_connection_failures is True
        assert batch_all_dead_device_connection_failures(excinfo.value) is True

    def test_mixed_dead_and_500_batch_never_gets_verdict(self, monkeypatch):
        """混合批次(一 dead-502 + 一 500)不得豁免 → verdict 必须 False(fail-closed)。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD@0", "SICK@1")
        baas.update_device_outbound_rule.side_effect = [
            _dead_connection_failure(),
            _http_status_failure(500, "INTERNAL_ERROR"),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert excinfo.value.all_dead_device_connection_failures is False

    def test_verdict_survives_device_service_rewrap_chain(self, monkeypatch):
        """端到端: 真实 updater 批处理 → 真实 BaasDeviceService.update_device_headers
        二次包装 → bot_service 视角的异常上 verdict 经 cause 链仍可取到。

        覆盖 baas_device_service.update_device_headers 的
        ``raise BaasDeviceServiceError(str(e)) from e`` 再包层: 自定属性不迁移,
        判定必须走 __cause__ 链。
        """
        from agentclaw.community.core.devices.errors import (
            batch_all_dead_device_connection_failures,
        )
        from agentclaw.community.core.devices.services.baas_device_service import (
            BaasDeviceService,
            BaasDeviceServiceError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("DEAD@0")
        baas.update_device_outbound_rule.side_effect = [_dead_connection_failure()]

        device_service = BaasDeviceService.__new__(BaasDeviceService)
        device_service._header_updater = updater

        with pytest.raises(BaasDeviceServiceError) as excinfo:
            device_service.update_device_headers(device=_device(), agent_pass_token="tok")

        assert batch_all_dead_device_connection_failures(excinfo.value) is True

    def test_non_dead_batch_has_no_verdict_through_rewrap(self, monkeypatch):
        """端到端负例: 纯 500 批次穿过同一再包链后不可被误判为 dead-dead(豁免假阳性)。"""
        from agentclaw.community.core.devices.errors import (
            batch_all_dead_device_connection_failures,
        )
        from agentclaw.community.core.devices.services.baas_device_service import (
            BaasDeviceService,
            BaasDeviceServiceError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("SICK@0")
        baas.update_device_outbound_rule.side_effect = [
            _http_status_failure(500, "INTERNAL_ERROR"),
        ]

        device_service = BaasDeviceService.__new__(BaasDeviceService)
        device_service._header_updater = updater

        with pytest.raises(BaasDeviceServiceError) as excinfo:
            device_service.update_device_headers(device=_device(), agent_pass_token="tok")

        assert batch_all_dead_device_connection_failures(excinfo.value) is False


@pytest.mark.unit
class TestAbsentDeviceBatchVerdict:
    """Confirmed 404-absence batches: verdict 豁免与 WARNING 观测降级 (fail-closed)。"""

    def test_all_absent_batch_carries_verdict_and_logs_warning(self, monkeypatch):
        """全部失败均为 confirmed 404 DEVICE_NOT_FOUND → verdict True(verify 目标
        可 skip, 不再每轮 fatal 重试), 批摘要降为 WARNING(known-permanent 状态),
        且 COSEC 红线保持: 不回显响应体/规则值。"""
        from agentclaw.community.core.devices.errors import (
            batch_all_dead_device_connection_failures,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("GONE-A@0", "GONE-B@1")
        baas.update_device_outbound_rule.side_effect = [
            _absent_device_failure(),
            _absent_device_failure(),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert excinfo.value.all_dead_device_connection_failures is True
        assert batch_all_dead_device_connection_failures(excinfo.value) is True

        # 纯 confirmed-absent 批次: 摘要走 WARNING, 不再制造每轮 ERROR 巡检签名。
        test_logger.error.assert_not_called()
        warnings = [
            call
            for call in test_logger.warning.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(warnings) == 1
        logged = " ".join(str(arg) for arg in warnings[0].args)
        assert "GONE-A@0" in logged and "DEVICE_NOT_FOUND" in logged
        assert "failed=2" in logged and "updated=0" in logged
        # COSEC: 只允许结构化 error_code, 不携带响应体/规则值回显。
        assert "sensitive-test-rule-value" not in logged
        assert "Physical device not found" not in logged

    def test_absent_and_connection_loss_batch_stays_error(self, monkeypatch):
        """混合批(1 台 404 confirmed-absent + 1 台 502 断连)保持 ERROR——
        含断连的批次可能覆盖存活沙箱网络断连, 不得降级; 但两台均为
        confirmed 死态 → verdict 仍为 True(verify 豁免契约一致)。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("GONE@0", "DEAD@1")
        baas.update_device_outbound_rule.side_effect = [
            _absent_device_failure(),
            _dead_connection_failure(),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert excinfo.value.all_dead_device_connection_failures is True
        test_logger.warning.assert_not_called()
        failure_errors = [
            call
            for call in test_logger.error.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_errors) == 1
        logged = " ".join(str(arg) for arg in failure_errors[0].args)
        assert "DEVICE_NOT_FOUND" in logged and "DEVICE_CONNECTION_FAILED" in logged

    def test_absent_and_500_batch_never_gets_verdict(self, monkeypatch):
        """混合批(1 台 404 + 1 台 500)不得豁免 → verdict False 且 ERROR(fail-closed)。"""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("GONE@0", "BROKEN@1")
        baas.update_device_outbound_rule.side_effect = [
            _absent_device_failure(),
            _http_status_failure(500, "INTERNAL_ERROR"),
        ]

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert excinfo.value.all_dead_device_connection_failures is False
        assert any(
            call.args
            and "device_batch_failures" in str(call.args[0])
            for call in test_logger.error.call_args_list
        )

    def test_absent_verdict_survives_device_service_rewrap(self, monkeypatch):
        """端到端: 纯 absent 批次经 baas_device_service 再包层后, bot_service 视角
        沿 __cause__ 链仍可取到 verdict(自定属性不迁移)。"""
        from agentclaw.community.core.devices.errors import (
            batch_all_dead_device_connection_failures,
        )
        from agentclaw.community.core.devices.services.baas_device_service import (
            BaasDeviceService,
            BaasDeviceServiceError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("GONE@0")
        baas.update_device_outbound_rule.side_effect = [_absent_device_failure()]

        device_service = BaasDeviceService.__new__(BaasDeviceService)
        device_service._header_updater = updater

        with pytest.raises(BaasDeviceServiceError) as excinfo:
            device_service.update_device_headers(device=_device(), agent_pass_token="tok")

        assert batch_all_dead_device_connection_failures(excinfo.value) is True
