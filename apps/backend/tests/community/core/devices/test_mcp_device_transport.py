"""Tests for mcp_device_transport — already-exists fallback and retry logic.

收编后 MCP 5 函数走注入的 ``transport``(post/get/put/delete + 相对 path），
不再裸 httpx。用 FakeTransport 断言走了 transport，业务包装(409-as-update /
bounded transient retry / listPolicy)保持一致。

The transport-agnostic helpers are shared Core code; concrete HTTP transports
remain in profile-specific composition roots. The moved Core
helper classifies HTTP failures via the transport-neutral exception aliases
re-exported from ``plugin_api.http_client`` (no ``httpx`` import in Core).
"""
import logging

import pytest
from unittest.mock import MagicMock, patch

from agentclaw.community.plugin_api.http_client import HttpClientRequestError
from agentclaw.community.core.devices.services import mcp_device_transport as mcp_transport
from agentclaw.community.core.devices.services.mcp_device_payload import (
    DeviceMCPConfig,
    is_already_exists_error,
)


def _make_config(server_code: str = "mcp.test.server") -> DeviceMCPConfig:
    return DeviceMCPConfig(
        server_code=server_code, transport="sse", url="http://mcp.test/sse", enabled=True,
    )


def _resp(status, text="", json_body=None):
    r = MagicMock(status_code=status, text=text)
    r.json.return_value = json_body if json_body is not None else {}
    return r


class FakeTransport:
    """Duck-typed transport：每 verb 返回预设 response（单个 / 列表按序 / 异常）。"""

    def __init__(self, responses):
        self._responses = responses
        self._i = 0
        self.calls = []

    def _next(self, verb, path):
        self.calls.append((verb, path))
        r = self._responses
        if isinstance(r, Exception):
            raise r
        if isinstance(r, list):
            cur = r[min(self._i, len(r) - 1)]
            self._i += 1
            if isinstance(cur, Exception):
                raise cur
            return cur
        return r

    def get(self, path):
        return self._next("GET", path)

    def post(self, path, *, json=None):
        return self._next("POST", path)

    def put(self, path, *, json=None):
        return self._next("PUT", path)

    def delete(self, path):
        return self._next("DELETE", path)


class TestIsAlreadyExistsError:
    def test_http_409(self):
        assert is_already_exists_error(Exception('Create failed: 409, {"detail":"Conflict"}')) is True

    def test_chinese_already_exists(self):
        assert is_already_exists_error(Exception('Create failed: 500, {"detail":"MCP server 已存在"}')) is True

    def test_english_already_exists(self):
        assert is_already_exists_error(Exception('Create failed: 500, {"detail":"MCP server already exists: x"}')) is True  # noqa: E501

    def test_arca_500_already_exists(self):
        e = Exception(
            'Create failed: 500, {"detail":"创建失败: mcp.config.create failed: '
            'MCP server already exists: mcp.ant.alipaybase-antlogsmcp.mcp-server"}'
        )
        assert is_already_exists_error(e) is True

    def test_other_error_not_matched(self):
        assert is_already_exists_error(Exception('Create failed: 500, {"detail":"Internal Server Error"}')) is False

    def test_network_error_not_matched(self):
        assert is_already_exists_error(Exception("Connection refused")) is False

    def test_404_not_matched(self):
        assert is_already_exists_error(Exception('Create failed: 404, {"detail":"Not Found"}')) is False


class TestPushSingleMcpAlreadyExistsFallback:
    def _patch_convert(self):
        return patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config())

    def test_fallback_on_http_500_already_exists(self):
        t = FakeTransport(None)
        exists_err = Exception('Create failed: 500, {"detail":"MCP server already exists: x"}')
        with self._patch_convert(), \
                patch.object(mcp_transport, "_create_mcp", side_effect=exists_err), \
                patch.object(mcp_transport, "_update_mcp") as update:
            assert mcp_transport.push_single_mcp(t, {"server_code": "x"}) is True
        update.assert_called_once()

    def test_fallback_on_http_409(self):
        t = FakeTransport(None)
        with self._patch_convert(), \
                patch.object(mcp_transport, "_create_mcp",
                             side_effect=Exception('Create failed: 409, {"detail":"Conflict"}')), \
                patch.object(mcp_transport, "_update_mcp") as update:
            assert mcp_transport.push_single_mcp(t, {"server_code": "x"}) is True
        update.assert_called_once()

    def test_fallback_on_chinese_already_exists(self):
        t = FakeTransport(None)
        with self._patch_convert(), \
                patch.object(mcp_transport, "_create_mcp",
                             side_effect=Exception("Create failed: 500, MCP server 已存在")), \
                patch.object(mcp_transport, "_update_mcp") as update:
            assert mcp_transport.push_single_mcp(t, {"server_code": "x"}) is True
        update.assert_called_once()

    def test_no_fallback_on_other_errors(self):
        t = FakeTransport(None)
        with self._patch_convert(), \
                patch.object(mcp_transport, "_create_mcp",
                             side_effect=Exception("Create failed: 500, Internal Server Error")), \
                patch.object(mcp_transport, "_update_mcp") as update:
            with pytest.raises(Exception, match="Internal Server Error"):
                mcp_transport.push_single_mcp(t, {"server_code": "x"})
        update.assert_not_called()

    def test_create_success_no_update(self):
        t = FakeTransport(None)
        with self._patch_convert(), \
                patch.object(mcp_transport, "_create_mcp") as create, \
                patch.object(mcp_transport, "_update_mcp") as update:
            assert mcp_transport.push_single_mcp(t, {"server_code": "x"}) is True
        create.assert_called_once()
        update.assert_not_called()


class TestCreateMcpNoRetryOnAlreadyExists:
    def test_no_retry_on_500_already_exists(self):
        t = FakeTransport(_resp(500, '{"detail":"MCP server already exists: mcp.test.server"}'))
        with pytest.raises(Exception, match="already exists"):
            mcp_transport._create_mcp(t, _make_config())
        assert len(t.calls) == 1

    def test_no_retry_on_409(self):
        t = FakeTransport(_resp(409, '{"detail":"Conflict"}'))
        with pytest.raises(Exception, match="409"):
            mcp_transport._create_mcp(t, _make_config())
        assert len(t.calls) == 1

    def test_retry_on_other_500_errors(self):
        t = FakeTransport(_resp(500, '{"detail":"Internal Server Error"}'))
        with patch("time.sleep") as sleep:
            with pytest.raises(Exception, match="Create MCP failed after 4 attempts"):
                mcp_transport._create_mcp(t, _make_config())
        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]
        assert t.calls[0] == ("POST", "/api/mcp")

    def test_retry_no_active_devices_then_success(self):
        t = FakeTransport([
            _resp(
                503,
                '{"detail":{"error":"NO_ACTIVE_DEVICES",'
                '"message":"No active devices found for bot"}}',
            ),
            _resp(201),
        ])

        with patch("time.sleep") as sleep:
            mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 2
        sleep.assert_called_once_with(1)

    def test_no_active_devices_exhausts_initial_plus_three_retries(self):
        t = FakeTransport(
            _resp(503, '{"detail":{"error":"NO_ACTIVE_DEVICES"}}')
        )

        with patch("time.sleep") as sleep:
            with pytest.raises(
                Exception,
                match="Create MCP failed after 4 attempts:.*NO_ACTIVE_DEVICES",
            ):
                mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]

    def test_request_error_recovers_within_bounded_retry_window(self):
        t = FakeTransport([HttpClientRequestError("not ready"), _resp(201)])

        with patch("time.sleep") as sleep:
            mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 2
        sleep.assert_called_once_with(1)

    def test_non_retryable_400_fails_immediately(self):
        t = FakeTransport(_resp(400, '{"detail":"invalid config"}'))

        with patch("time.sleep") as sleep:
            with pytest.raises(Exception, match="Create failed: 400"):
                mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 1
        sleep.assert_not_called()


class TestOfflineShortCircuit:
    """Structured BaaS offline envelopes raise DeviceOfflineError with 0 retries.

    Offline is a steady provider state (the machine/device cannot answer), so
    the transient window must not multiply doomed device writes; the caller
    degrades the whole batch to PENDING instead.
    """

    @pytest.mark.parametrize(
        ("status_code", "body"),
        [
            (502, '{"detail":{"error":"MACHINE_OFFLINE"}}'),
            (502, '{"detail":{"error":"MACHINE_NOT_CONNECTED"}}'),
            (504, '{"detail":{"error_code":"MACHINE_OFFLINE"}}'),
            (404, '{"detail":{"error":"MACHINE_NOT_FOUND"}}'),
            (409, '{"detail":{"error_code":"INSTANCE_NOT_ASSIGNED"}}'),
            (503, '{"detail":{"error":"DEVICE_OFFLINE"}}'),
            (404, '{"detail":{"error":"NO_ACTIVE_DEVICES"}}'),
        ],
    )
    def test_offline_envelope_raises_immediately_with_one_call(self, status_code, body):
        t = FakeTransport(_resp(status_code, text=body))

        with patch("time.sleep") as sleep:
            with pytest.raises(mcp_transport.DeviceOfflineError) as exc_info:
                mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 1, "offline is steady state: zero transient retries"
        sleep.assert_not_called()
        # Fixed message only — the upstream envelope never leaks into logs.
        assert str(exc_info.value) == "Device is offline"

    def test_genuine_502_without_offline_marker_still_retries(self):
        t = FakeTransport(_resp(502, text='{"detail":"upstream failed"}'))

        with patch("time.sleep") as sleep:
            with pytest.raises(
                mcp_transport.McpDeliveryReasonError,
                match="Create MCP failed after 4 attempts: HTTP_502",
            ) as exc_info:
                mcp_transport._create_mcp(t, _make_config())

        assert exc_info.value.safe_reason == "HTTP_502"
        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]

    def test_push_single_mcp_offline_propagates_without_error_log(self, caplog):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "_create_mcp", side_effect=DeviceOfflineError("Device is offline")):
            with caplog.at_level("INFO"):
                with pytest.raises(DeviceOfflineError):
                    mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})

        assert not [
            r for r in caplog.records if r.levelno >= logging.ERROR
        ], "offline is a steady state: the per-MCP path must not reach ERROR level"
        assert any(
            r.levelno == logging.WARNING and "Device offline" in r.getMessage()
            for r in caplog.records
        )

    def test_remove_mcp_offline_returns_false_without_error_log(self, caplog):
        from agentclaw.community.core.devices.services.device_context import (
            DeviceOfflineError,
        )

        with patch.object(mcp_transport, "_delete_mcp", side_effect=DeviceOfflineError("Device is offline")):
            with caplog.at_level("INFO"):
                assert mcp_transport.remove_mcp(FakeTransport(None), "x") is False

        assert not [
            r for r in caplog.records if r.levelno >= logging.ERROR
        ], "offline removal replays on the next full convergence: no ERROR noise"

    def test_offline_never_disables_the_transient_startup_window(self):
        # 503 NO_ACTIVE_DEVICES during the publish/startup window stays a
        # transient retry, then converges — preserved contract.
        t = FakeTransport([
            _resp(503, '{"detail":{"error":"NO_ACTIVE_DEVICES"}}'),
            _resp(201),
        ])

        with patch("time.sleep") as sleep:
            mcp_transport._create_mcp(t, _make_config())

        assert len(t.calls) == 2
        sleep.assert_called_once_with(1)


class TestProbeMcp:
    def test_present(self):
        assert mcp_transport.probe_mcp(FakeTransport(_resp(200)), "x") is True

    def test_absent(self):
        assert mcp_transport.probe_mcp(FakeTransport(_resp(404)), "x") is False

    def test_transport_error_is_absent(self):
        assert mcp_transport.probe_mcp(FakeTransport(HttpClientRequestError("boom")), "x") is False


class TestFilterServers:
    def test_success(self):
        t = FakeTransport(_resp(200, json_body={"success": True}))
        assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is True

    def test_device_reports_failure(self):
        t = FakeTransport(_resp(200, json_body={"success": False, "message": "nope"}))
        assert mcp_transport.filter_servers(t, []) is False

    def test_non_200(self):
        t = FakeTransport(_resp(400, text="bad"))
        with patch("time.sleep") as sleep:
            assert mcp_transport.filter_servers(t, []) is False
        assert len(t.calls) == 1
        sleep.assert_not_called()

    def test_retry_then_success(self):
        t = FakeTransport([_resp(500), _resp(200, json_body={"success": True})])
        with patch("time.sleep") as sleep:
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is True
        sleep.assert_called_once_with(1)

    def test_no_active_devices_exhausts_initial_plus_three_retries(self):
        t = FakeTransport(
            _resp(503, text='{"detail":{"error":"NO_ACTIVE_DEVICES"}}')
        )

        with patch("time.sleep") as sleep:
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is False

        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]

    def test_no_active_devices_404_is_expected_steady_state(self, caplog):
        # 404 NO_ACTIVE_DEVICES = bot 无活跃设备的稳态：重试层短路成
        # DeviceOfflineError（0 次重试）,filter-servers 按期望状态处理——
        # 成功返回、不产生 ERROR 级日志。
        t = FakeTransport(
            _resp(
                404,
                text='{"detail":{"error":"NO_ACTIVE_DEVICES","message":'
                     '"No active devices found for bot: BOT-a9d0cbdb812a4bddb0df3b5ef01e7511"}}',
            )
        )
        with patch("time.sleep") as sleep, \
                caplog.at_level(logging.ERROR, logger="start"):
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is True
        assert len(t.calls) == 1
        sleep.assert_not_called()
        assert not [
            r for r in caplog.records
            if r.levelno >= logging.ERROR and "filter-servers" in r.getMessage()
        ]

    def test_no_active_devices_404_logs_expected_warning(self, caplog):
        t = FakeTransport(_resp(404, text='{"detail":{"error":"NO_ACTIVE_DEVICES"}}'))
        with caplog.at_level(logging.WARNING, logger="start"):
            assert mcp_transport.filter_servers(t, []) is True
        assert any(
            r.levelno == logging.WARNING
            and "device offline" in r.getMessage()
            and "expected steady state" in r.getMessage()
            for r in caplog.records
        )

    def test_machine_offline_502_is_steady_state_not_retried(self, caplog):
        # 502 MACHINE_OFFLINE（BaaS 结构化离线信封）= 稳态：0 次重试,
        # filter-servers 空投即满足期望状态,不产生 ERROR 级日志。
        t = FakeTransport(
            _resp(
                502,
                text='{"detail":{"error":"MACHINE_OFFLINE",'
                     '"message":"Machine is registered but not connected"}}',
            )
        )
        with patch("time.sleep") as sleep, \
                caplog.at_level(logging.ERROR, logger="start"):
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is True
        assert len(t.calls) == 1
        sleep.assert_not_called()
        assert not [
            r for r in caplog.records
            if r.levelno >= logging.ERROR and "filter-servers" in r.getMessage()
        ]

    def test_other_404_still_logs_error_and_fails(self, caplog):
        # 回归护栏：非 NO_ACTIVE_DEVICES 的 404 维持失败 + ERROR 日志。
        t = FakeTransport(_resp(404, text='{"detail":{"error":"OTHER"}}'))
        with caplog.at_level(logging.ERROR, logger="start"):
            assert mcp_transport.filter_servers(t, []) is False
        assert any(
            r.levelno >= logging.ERROR and "filter-servers error" in r.getMessage()
            for r in caplog.records
        )

    def test_request_error_returns_false(self):
        with patch("time.sleep"):
            assert mcp_transport.filter_servers(FakeTransport(HttpClientRequestError("net")), []) is False



class TestPushSingleErrorLogs:
    """The per-MCP failure log lines must preserve credential redaction while
    surfacing bounded reason codes for typed delivery errors.

    These ERROR lines are the device-side counterpart to the fan-out digest:
    typed ``McpDeliveryReasonError`` failures expose their fixed ``safe_reason``
    for error aggregation, while arbitrary exceptions log only the class name.
    """

    def test_request_error_log_redacts_raw_message_and_raises_typed_reason(self, caplog):
        secret_msg = "https://user:secret-token-xyz@example.com/v1?api_key=sk-test-999"
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "_create_mcp", side_effect=HttpClientRequestError(secret_msg)):
            with caplog.at_level("ERROR"):
                with pytest.raises(mcp_transport.McpDeliveryReasonError, match="Network error syncing") as exc_info:
                    mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})
        assert exc_info.value.safe_reason == "NETWORK_ERROR"
        messages = [rec.getMessage() for rec in caplog.records]
        assert any(
            "[mcp_transport] Failed to sync single MCP: RequestError" in msg
            for msg in messages
        ), "transport failure log must retain the exception class name"
        joined = "\n".join(messages)
        for forbidden in ("secret-token-xyz", "sk-test-999", "example.com"):
            assert forbidden not in joined

    def test_typed_delivery_reason_error_logs_safe_reason_without_raw_message(self, caplog):
        typed_err = mcp_transport.McpDeliveryReasonError(
            "HTTP_500",
            "Create MCP failed after 4 attempts: HTTP_500",
        )
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "_create_mcp", side_effect=typed_err):
            with caplog.at_level("ERROR"):
                with pytest.raises(mcp_transport.McpDeliveryReasonError):
                    mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})
        assert any(
            "[mcp_transport] Unexpected error during sync single: McpDeliveryReasonError (HTTP_500)"
            in rec.getMessage()
            for rec in caplog.records
        ), "typed delivery errors must surface their bounded safe_reason"

    def test_untyped_unexpected_error_redacts_sensitive_url_and_token(self, caplog):
        secret_msg = "https://user:secret-token-xyz@example.com/v1?api_key=sk-test-999"
        with patch.object(mcp_transport, "convert_to_device_format", side_effect=RuntimeError(secret_msg)):
            with caplog.at_level("ERROR"):
                with pytest.raises(RuntimeError):
                    mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})
        messages = [rec.getMessage() for rec in caplog.records]
        assert any(
            "[mcp_transport] Unexpected error during sync single: RuntimeError" in msg
            for msg in messages
        ), "untyped failures must log only the exception class name"
        joined = "\n".join(messages)
        for forbidden in ("secret-token-xyz", "sk-test-999", "example.com"):
            assert forbidden not in joined

    def test_mcp_delivery_reason_error_rejects_unknown_reason_code(self):
        with pytest.raises(ValueError, match="Unsupported MCP delivery reason code"):
            mcp_transport.McpDeliveryReasonError("https://secret.invalid/token")

    def test_http_status_safe_reason_mapping(self):
        assert mcp_transport.http_status_safe_reason(500) == "HTTP_500"
        assert mcp_transport.http_status_safe_reason(503) == "HTTP_503"
        assert mcp_transport.http_status_safe_reason(400) == "HTTP_4XX"
        assert mcp_transport.http_status_safe_reason(429) == "HTTP_4XX"
        assert mcp_transport.http_status_safe_reason(599) == "HTTP_ERROR"

    def test_retry_exhausted_request_error_raises_typed_network_reason(self):
        with patch("time.sleep"):
            with pytest.raises(
                mcp_transport.McpDeliveryReasonError,
                match="Create MCP failed after 4 attempts: RequestError",
            ) as exc_info:
                mcp_transport._create_mcp(FakeTransport(HttpClientRequestError("net")), _make_config())
        assert exc_info.value.safe_reason == "NETWORK_ERROR"

    def test_convert_to_device_format_missing_endpoint_raises_typed_reason(self):
        with pytest.raises(mcp_transport.McpDeliveryReasonError) as exc_info:
            mcp_transport.convert_to_device_format({"server_code": "mcp.x", "endpoints": []})
        assert exc_info.value.safe_reason == "MISSING_ENDPOINT"

    def test_payload_prep_missing_endpoint_logs_warning_not_error(self, caplog):
        # MISSING_ENDPOINT (the MCP Center has no usable endpoint for the
        # target env) is a steady-state config skip, not a runtime fault. It
        # must not reach the ERROR/CDO ONLINE_ERROR channel — warn instead —
        # while still raising the typed reason so the projection records the
        # skip (mirrors the offline-device warning treatment).
        typed_err = mcp_transport.McpDeliveryReasonError(
            "MISSING_ENDPOINT",
            "MCP服务器 mcp.x 没有可用的PROD环境端点(OFFICE/INTERNET网络)，请检查MCP Center配置",
        )
        with patch.object(mcp_transport, "convert_to_device_format", side_effect=typed_err):
            with caplog.at_level("DEBUG"):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as exc_info:
                    mcp_transport.push_single_mcp(
                        FakeTransport(None), {"server_code": "mcp.x"}
                    )
        assert exc_info.value.safe_reason == "MISSING_ENDPOINT"
        assert not [
            rec for rec in caplog.records if rec.levelno >= logging.ERROR
        ], "MISSING_ENDPOINT is a steady-state config skip, not a runtime fault"
        assert any(
            rec.levelno == logging.WARNING
            and "no usable endpoint" in rec.getMessage()
            and "McpDeliveryReasonError (MISSING_ENDPOINT)" in rec.getMessage()
            for rec in caplog.records
        )

class TestPushSingleRequestError:
    def test_request_error_wrapped_and_raised(self):
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "_create_mcp", side_effect=HttpClientRequestError("net")):
            with pytest.raises(Exception, match="Network error syncing"):
                mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})


class TestRemoveMcp:
    def test_success(self):
        with patch.object(mcp_transport, "_delete_mcp") as d:
            assert mcp_transport.remove_mcp(FakeTransport(None), "x") is True
        d.assert_called_once()

    def test_failure_swallowed(self):
        with patch.object(mcp_transport, "_delete_mcp", side_effect=Exception("boom")):
            assert mcp_transport.remove_mcp(FakeTransport(None), "x") is False


class TestUpdateMcp:
    def test_success(self):
        mcp_transport._update_mcp(FakeTransport(_resp(200)), _make_config())  # no raise

    def test_retry_exhausted_raises(self):
        t = FakeTransport(_resp(500, text="err"))
        with patch("time.sleep") as sleep:
            with pytest.raises(Exception, match="Update MCP failed after 4 attempts"):
                mcp_transport._update_mcp(t, _make_config())

        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]

    def test_non_retryable_400_fails_immediately(self):
        t = FakeTransport(_resp(400, text="bad request"))
        with patch("time.sleep") as sleep:
            with pytest.raises(Exception, match="Update failed: 400"):
                mcp_transport._update_mcp(t, _make_config())

        assert len(t.calls) == 1
        sleep.assert_not_called()


class TestDeleteMcp:
    def test_success_204(self):
        mcp_transport._delete_mcp(FakeTransport(_resp(204)), "x")  # no raise

    def test_404_is_success(self):
        mcp_transport._delete_mcp(FakeTransport(_resp(404)), "x")

    def test_retry_exhausted_swallows(self):
        t = FakeTransport(_resp(500, text="err"))
        with patch("time.sleep") as sleep:
            mcp_transport._delete_mcp(t, "x")  # logs + returns

        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]
