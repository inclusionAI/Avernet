"""BaaS 设备 header 批量更新的失败隔离与日志分级契约.

当逻辑 Bot 名下存在已销毁/断连的物理设备(HTTP 502 ``DEVICE_CONNECTION_FAILED``)时,
单个失联物理设备不应中断整批扇出循环。本文件锁定:
1. 单设备失败不阻断同 bot 其余存活设备的更新;
2. 仅当批次内全部失败均为确认的 502 ``DEVICE_CONNECTION_FAILED`` 时收敛为 WARNING,
   含任意非死设备故障(500/403/ConnectError/RuntimeError 等)必须保持 ERROR;
3. 失败仍原样抛出(上游 binding 收集 / 响应 500 可重试契约与 cause 链不变)。
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.devices.models import AllocatedDevice
from agentclaw.community.core.devices.services import baas_device_header_updater
from agentclaw.community.core.devices.services.baas_device_header_updater import (
    BaasDeviceHeaderUpdater,
)
from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError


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


def _devices(*paas_ids: str) -> list[dict]:
    return [
        {
            "device_uuid": f"uuid-{index}",
            "provider_device_id": paas_id,
            "status": "ACTIVE",
        }
        for index, paas_id in enumerate(paas_ids)
    ]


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

    def test_partial_failure_raises_with_converged_warning(self, monkeypatch):
        """批次内有失败仍抛出(上游 500 可重试契约不变), 但日志收敛为一行 WARNING。"""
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
        origin = excinfo.value.__cause__
        assert isinstance(origin, DeviceHeaderUpdateFailure)
        assert origin.sandbox_id == "DEAD@0"

        # 收敛: 失败明细只出现一行 WARNING, 不再逐层 ERROR。
        test_logger.error.assert_not_called()
        failure_warnings = [
            call
            for call in test_logger.warning.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_warnings) == 1
        logged = " ".join(str(arg) for arg in failure_warnings[0].args)
        assert "DEAD@0" in logged
        assert "DEVICE_CONNECTION_FAILED" in logged
        assert "failed=1" in logged and "updated=1" in logged
        # COSEC: 批次汇总只允许结构化 error_code, 不携带响应体/异常文本回显。
        assert "sensitive-test-rule-value" not in logged
        assert "Physical provider not connected" not in logged

    def test_all_devices_failed_raises_with_summary(self, monkeypatch):
        """全部设备失败时仍抛出, 汇总消息包含每台设备的原因摘要。"""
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
        test_logger.error.assert_not_called()
        failure_warnings = [
            call
            for call in test_logger.warning.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_warnings) == 1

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

    def test_single_device_mode_failure_still_raises(self, monkeypatch):
        """单设备模式(device_uuid 定向)502 死设备失败记 WARNING 并保持抛出语义。"""
        from agentclaw.community.core.devices.errors import is_dead_device_connection_failure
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
        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=device)

        assert is_dead_device_connection_failure(excinfo.value) is True
        test_logger.error.assert_not_called()
        assert any(
            call.args and "BaaS API error" in str(call.args[0])
            for call in test_logger.warning.call_args_list
        )

    def test_mixed_batch_dead_device_and_500_logs_error(self, monkeypatch):
        """混合批次(1 台 502 死设备 + 1 台 500 故障)必须保持 ERROR 且不误判为纯死设备。"""
        from agentclaw.community.core.devices.errors import is_dead_device_connection_failure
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
        assert is_dead_device_connection_failure(excinfo.value) is False
        failure_errors = [
            call
            for call in test_logger.error.call_args_list
            if call.args and "device_batch_failures" in str(call.args[0])
        ]
        assert len(failure_errors) == 1
        assert not any(
            call.args and "device_batch_failures" in str(call.args[0])
            for call in test_logger.warning.call_args_list
        )

    @pytest.mark.parametrize(
        "exc_factory",
        [
            lambda: httpx.ConnectError("connection refused"),
            lambda: RuntimeError("unexpected failure"),
        ],
    )
    def test_batch_non_dead_exceptions_log_error(self, monkeypatch, exc_factory):
        """批次中出现传输异常或非预期异常时必须记 ERROR。"""
        from agentclaw.community.core.devices.errors import is_dead_device_connection_failure
        from agentclaw.community.core.devices.services.baas_device_header_updater import (
            BaasDeviceHeaderUpdateError,
        )

        test_logger = MagicMock()
        monkeypatch.setattr(baas_device_header_updater, "logger", test_logger)
        updater, baas = _updater()
        baas.list_devices_by_bot_uuid.return_value = _devices("BROKEN@0")
        baas.update_device_outbound_rule.side_effect = exc_factory()

        with pytest.raises(BaasDeviceHeaderUpdateError) as excinfo:
            updater.update(device=_device())

        assert is_dead_device_connection_failure(excinfo.value) is False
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
