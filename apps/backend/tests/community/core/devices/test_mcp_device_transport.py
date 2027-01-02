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
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.devices.services import mcp_device_transport as mcp_transport
from agentclaw.community.core.devices.services.mcp_device_payload import (
    DeviceMCPConfig,
    McpDeliveryReasonError,
    format_safe_mcp_error_digest,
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

    def test_mcp_delivery_reason_error_rejects_non_identifier_origin(self):
        """origin is a credential boundary: a raw ``str(error)`` (URLs,
        tokens, credentials) must never ride into the digest, so only bare
        Python identifiers are accepted; None stays suffix-free."""
        # None is the degenerate case: digest carries no ``<- origin`` suffix.
        err_none = mcp_transport.McpDeliveryReasonError("BAAS_API_ERROR", origin=None)
        assert err_none.origin is None
        assert format_safe_mcp_error_digest(err_none) == "McpDeliveryReasonError (BAAS_API_ERROR)"
        # A bare class name is accepted, and surfaces in the digest verbatim.
        err_class = mcp_transport.McpDeliveryReasonError("BAAS_API_ERROR", origin="BaasBotNotFoundError")
        assert err_class.origin == "BaasBotNotFoundError"
        assert format_safe_mcp_error_digest(err_class) == (
            "McpDeliveryReasonError (BAAS_API_ERROR) <- BaasBotNotFoundError"
        )
        # A raw exception message (the redaction-leak shape) is rejected.
        leak = "BaaS error: https://user:secret-token-xyz@example.com"
        with pytest.raises(ValueError, match="bare Python identifier"):
            mcp_transport.McpDeliveryReasonError("BAAS_API_ERROR", origin=leak)
        # Empty / non-identifier / non-str origins are rejected too.
        with pytest.raises(ValueError, match="bare Python identifier"):
            mcp_transport.McpDeliveryReasonError("BAAS_API_ERROR", origin="")
        with pytest.raises(ValueError, match="bare class name"):
            mcp_transport.McpDeliveryReasonError("BAAS_API_ERROR", origin=123)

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

class TestPushSingleRequestError:
    def test_request_error_wrapped_and_raised(self):
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "_create_mcp", side_effect=HttpClientRequestError("net")):
            with pytest.raises(Exception, match="Network error syncing"):
                mcp_transport.push_single_mcp(FakeTransport(None), {"server_code": "x"})


class TestBaasServiceErrorClassification:
    """BaaS 失败经 push_single_mcp 同步路径的分流保持 get_http_info 的三类区分。

    BaasNoActiveDevicesError → DeviceOfflineError（稳态、0 重试，与结构化
    404 封套/dev 的 raise_if_unavailable 同语义）；BaasTransientServiceError →
    参与有界重试、耗尽后 BAAS_TRANSIENT_ERROR；其余 BaasServiceError →
    BAAS_API_ERROR。三种终态的 credential-safe digest 必须互相可区分，且
    原始异常类名经 bounded origin 进入 digest。"""

    def test_baas_api_error_classified_with_reason_and_server_code(self, caplog):
        t = FakeTransport(BaasServiceError("BaaS API error: bot is not active"))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            with caplog.at_level(logging.ERROR):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert excinfo.value.safe_reason == "BAAS_API_ERROR"
        assert len(t.calls) == 1
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert errors, "failure must reach the ERROR channel with a typed reason"
        joined = " ".join(r.getMessage() for r in errors)
        assert "BAAS_API_ERROR" in joined
        assert "mcp.test.server" in joined
        # 凭据安全反例：原始 BaaS message 不允许进日志（沿 #5433 digest 设计）。
        assert "bot is not active" not in joined

    def test_baas_api_error_not_retried(self):
        """负例：BaaS API 错误是 bot 级失败，不得进瞬时重试环（0 重试）。"""
        t = FakeTransport(BaasServiceError("BaaS API error: bot is not active"))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock:
            with pytest.raises(mcp_transport.McpDeliveryReasonError):
                mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert len(t.calls) == 1
        time_mock.sleep.assert_not_called()

    def test_unrelated_error_not_wrapped(self, caplog):
        """负例：无关异常保持既有 catch-all 语义（digest 仅类名，原样上抛）。"""
        t = FakeTransport(ValueError("boom"))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            with caplog.at_level(logging.ERROR):
                with pytest.raises(ValueError, match="boom"):
                    mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        joined = " ".join(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
        assert "ValueError" in joined
        assert "BAAS_API_ERROR" not in joined

    def test_no_active_devices_maps_to_device_offline_zero_retries(self, caplog):
        """BaasNoActiveDevicesError 与结构化 404 封套同语义：0 重试、
        DeviceOfflineError 稳态通道（上游降级 PENDING），不得进 ERROR。"""
        t = FakeTransport(BaasNoActiveDevicesError(status_code=404))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock:
            with caplog.at_level(logging.WARNING):
                with pytest.raises(mcp_transport.DeviceOfflineError) as excinfo:
                    mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert str(excinfo.value) == "Device is offline"
        assert len(t.calls) == 1
        time_mock.sleep.assert_not_called()
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert not errors, "offline steady state must not reach the ERROR channel"
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any(
            "Device offline while syncing MCP" in msg
            for msg in warnings
        ), "offline signal must keep the steady-state warning channel"

    def test_transient_service_error_retries_then_classifies_with_attempt_count(self, caplog):
        """BaasTransientServiceError 参与 1+2+4 有界重试；耗尽后归一为
        BAAS_TRANSIENT_ERROR 并在 message/digest 里保留尝试次数与原始类名。"""
        t = FakeTransport(
            BaasTransientServiceError(
                "BaaS transport failure: https://user:secret-token-xyz@example.com"
            )
        )
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock:
            with caplog.at_level(logging.ERROR):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert excinfo.value.safe_reason == "BAAS_TRANSIENT_ERROR"
        assert str(excinfo.value) == (
            "Create MCP failed after 4 attempts: BaasTransientServiceError"
        )
        assert len(t.calls) == 4
        assert [c.args[0] for c in time_mock.sleep.call_args_list] == [1, 2, 4]
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert any(
            "McpDeliveryReasonError (BAAS_TRANSIENT_ERROR) <- BaasTransientServiceError"
            in msg
            for msg in errors
        ), "digest must carry the bounded transient reason plus the original class"
        joined = " ".join(errors)
        for forbidden in ("secret-token-xyz", "example.com"):
            assert forbidden not in joined, "raw BaaS message must stay redacted"

    def test_transient_service_error_recovers_within_retry_window(self):
        """瞬时 BaaS 失败在窗口内自愈则投递成功（证明进了重试环而非立即终止）。"""
        t = FakeTransport([BaasTransientServiceError("BaaS transport failure: 502"), _resp(201)])
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock:
            assert mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"}) is True
        assert len(t.calls) == 2
        time_mock.sleep.assert_called_once_with(1)

    def test_baas_subclass_rejection_keeps_original_class_in_digest(self, caplog):
        """bot 级拒绝的其它 BaasServiceError 子类走 BAAS_API_ERROR，digest 经
        bounded origin 保留原始类名（不落原始 message）。"""
        t = FakeTransport(BaasBotNotFoundError("BaaS bot not found: bot-secret-123"))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            with caplog.at_level(logging.ERROR):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert excinfo.value.safe_reason == "BAAS_API_ERROR"
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert any(
            "McpDeliveryReasonError (BAAS_API_ERROR) <- BaasBotNotFoundError" in msg
            for msg in errors
        ), "digest must keep the original subclass class name"
        joined = " ".join(errors)
        assert "bot-secret-123" not in joined

    def test_three_baas_failure_digests_stay_distinct(self, caplog):
        """核心反例（CR 6542052880）：三种 BaaS 失败不得塌缩成同一个
        McpDeliveryReasonError (BAAS_API_ERROR)；digest 两两可区分。"""
        digests = []

        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            # 1) offline: BaasNoActiveDevicesError → DeviceOfflineError（稳态）
            with pytest.raises(mcp_transport.DeviceOfflineError) as excinfo:
                mcp_transport.push_single_mcp(
                    FakeTransport(BaasNoActiveDevicesError(status_code=404)),
                    {"server_code": "mcp.test.server"},
                )
            digests.append(format_safe_mcp_error_digest(excinfo.value))
            # 2) transient: 耗尽 → BAAS_TRANSIENT_ERROR
            with patch.object(mcp_transport, "time"):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(
                        FakeTransport(BaasTransientServiceError("BaaS transport failure: 503")),
                        {"server_code": "mcp.test.server"},
                    )
            digests.append(format_safe_mcp_error_digest(excinfo.value))
            # 3) bot 级 API 拒绝: 基类 → BAAS_API_ERROR
            with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                mcp_transport.push_single_mcp(
                    FakeTransport(BaasServiceError("BaaS API error: bot is not active")),
                    {"server_code": "mcp.test.server"},
                )
            digests.append(format_safe_mcp_error_digest(excinfo.value))

        assert digests == [
            "DeviceOfflineError",
            "McpDeliveryReasonError (BAAS_TRANSIENT_ERROR) <- BaasTransientServiceError",
            "McpDeliveryReasonError (BAAS_API_ERROR) <- BaasServiceError",
        ]
        assert len(set(digests)) == 3, "offline/transient/rejected digests must stay distinct"

    @pytest.mark.parametrize("status_code", [404, 503])
    def test_no_active_devices_folds_to_offline_for_both_404_and_503(
        self, status_code, caplog
    ):
        """解析层（get_http_info）对 404 与 503 NO_ACTIVE_DEVICES 均抛
        BaasNoActiveDevicesError，重试层统一折叠为 DeviceOfflineError（0 重试
        稳态），不按 status_code 区分——锁定解析层 404/503 折叠同构。"""
        t = FakeTransport(BaasNoActiveDevicesError(status_code=status_code))
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.WARNING):
            with pytest.raises(mcp_transport.DeviceOfflineError):
                mcp_transport.push_single_mcp(t, {"server_code": "mcp.test.server"})
        assert len(t.calls) == 1
        time_mock.sleep.assert_not_called()
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


class TestBaasInvokeTransportRealSeamClassification:
    """Lock the real transport seam the transport-agnostic tests inject around.

    ``TestBaasServiceErrorClassification`` injects BaaS failures through
    ``FakeTransport`` (the exception is raised at the verb layer). The defect
    path is ``BaasInvokeTransport.post`` → ``_http_info`` →
    ``BaasService.get_http_info`` raising, which then propagates into
    ``_request_with_transient_retry``. Drive the real transport with a fake
    ``BaasService`` whose ``get_http_info`` raises the three families, so the
    ``get_http_info``-raises-in-``post`` chain is exercised end-to-end through
    the sync path rather than only proved statically.
    """

    def _make_transport(self, exc):
        from agentclaw.community.core.devices.services.baas_invoke_transport import (
            BaasInvokeTransport,
        )

        baas_service = MagicMock()
        baas_service.get_http_info.side_effect = exc
        transport = BaasInvokeTransport(
            bind_id=42, engine_port=20003, tenant="team_claw", baas_service=baas_service
        )
        return transport, baas_service

    def test_offline_raised_in_get_http_info_folds_to_device_offline(self, caplog):
        transport, baas_service = self._make_transport(
            BaasNoActiveDevicesError(status_code=404)
        )
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.WARNING):
            with pytest.raises(mcp_transport.DeviceOfflineError):
                mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
        # Real seam: get_http_info is the call site that raised; offline is 0 retries.
        assert baas_service.get_http_info.call_count == 1
        time_mock.sleep.assert_not_called()
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
            "offline steady state must stay off the ERROR channel through the real seam"
        )

    def test_transient_raised_in_get_http_info_retries_then_classifies(self, caplog):
        transport, baas_service = self._make_transport(
            BaasTransientServiceError(
                "BaaS transport failure: https://user:secret-token-xyz@example.com"
            )
        )
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()), \
                patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.ERROR):
            with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
        assert excinfo.value.safe_reason == "BAAS_TRANSIENT_ERROR"
        # Real seam: get_http_info raised on every retry attempt (1 + 2 + 4 window).
        assert baas_service.get_http_info.call_count == 4
        assert [c.args[0] for c in time_mock.sleep.call_args_list] == [1, 2, 4]
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert any(
            "McpDeliveryReasonError (BAAS_TRANSIENT_ERROR) <- BaasTransientServiceError" in msg
            for msg in errors
        ), "digest must carry the bounded transient reason plus the original class via the real seam"
        joined = " ".join(errors)
        for forbidden in ("secret-token-xyz", "example.com"):
            assert forbidden not in joined, "raw BaaS message must stay redacted via the real seam"

    def test_bot_rejection_raised_in_get_http_info_classifies_immediately(self, caplog):
        transport, baas_service = self._make_transport(
            BaasServiceError("BaaS API error: bot is not active")
        )
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            with caplog.at_level(logging.ERROR):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
        assert excinfo.value.safe_reason == "BAAS_API_ERROR"
        # Real seam: bot-level rejection is 0 retries — get_http_info raises once.
        assert baas_service.get_http_info.call_count == 1
        errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        joined = " ".join(errors)
        assert "BAAS_API_ERROR" in joined and "BaasServiceError" in joined
        assert "bot is not active" not in joined, "raw BaaS message must stay redacted via the real seam"

    def test_three_families_keep_distinct_digests_through_the_real_seam(self):
        """The whole point of the fix: through the real transport seam the three
        ``get_http_info`` failures must NOT collapse into one token — they keep the
        credential-safe digests dev distinguishes, locking the seam."""
        digests = []
        with patch.object(mcp_transport, "convert_to_device_format", return_value=_make_config()):
            transport, _ = self._make_transport(BaasNoActiveDevicesError(status_code=404))
            with pytest.raises(mcp_transport.DeviceOfflineError) as excinfo:
                mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
            digests.append(format_safe_mcp_error_digest(excinfo.value))

            transport, _ = self._make_transport(
                BaasTransientServiceError("BaaS transport failure: 503")
            )
            with patch.object(mcp_transport, "time"):
                with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                    mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
            digests.append(format_safe_mcp_error_digest(excinfo.value))

            transport, _ = self._make_transport(
                BaasServiceError("BaaS API error: bot is not active")
            )
            with pytest.raises(mcp_transport.McpDeliveryReasonError) as excinfo:
                mcp_transport.push_single_mcp(transport, {"server_code": "mcp.test.server"})
            digests.append(format_safe_mcp_error_digest(excinfo.value))

        assert digests == [
            "DeviceOfflineError",
            "McpDeliveryReasonError (BAAS_TRANSIENT_ERROR) <- BaasTransientServiceError",
            "McpDeliveryReasonError (BAAS_API_ERROR) <- BaasServiceError",
        ]
        assert len(set(digests)) == 3, "the three digests must stay distinct through the real seam"


class TestBaasClassificationDeclareDeleteBranches:
    """BaaS 解析路径异常的离线/拒绝分流在 Declare(filter_servers) 与
    Delete(remove_mcp/_delete_mcp) 两个受影响分支同样生效，且与 Create 路径
    一致。锁定「Declare 归一 True、Delete 归一 False」的稳态语义。"""

    def test_filter_servers_baas_no_active_devices_folds_to_offline_expected_state(self, caplog):
        # Declare 路径：get_http_info 抛 BaasNoActiveDevicesError → 重试层折叠为
        # DeviceOfflineError（0 重试、稳态）；filter_servers 按期望状态返回 True
        # （空投即满足），不进 ERROR 通道。
        t = FakeTransport(BaasNoActiveDevicesError(status_code=503))
        with patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.WARNING):
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is True
        assert len(t.calls) == 1
        time_mock.sleep.assert_not_called()
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
            "offline steady state must not reach the ERROR channel on the Declare path"
        )
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any(
            "device offline" in m and "expected steady state" in m for m in warnings
        ), "Declare offline must keep the steady-state warning channel"

    def test_filter_servers_baas_api_rejection_returns_false_with_error_log(self, caplog):
        # 对照例：bot 级 BaasServiceError 拒绝不是稳态，filter_servers 不得按期望
        # 状态吃成 True，而是返回 False 并进 ERROR 通道（区别于离线→True）。
        t = FakeTransport(BaasServiceError("BaaS API error: bot is not active"))
        with caplog.at_level(logging.ERROR):
            assert mcp_transport.filter_servers(t, [{"server_code": "a"}]) is False
        assert len(t.calls) == 1
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors, "bot-level BaaS rejection on the Declare path must reach the ERROR channel"
        assert "bot is not active" not in " ".join(errors)

    def test_remove_mcp_baas_no_active_devices_folds_to_offline_returns_false(self, caplog):
        # Delete 路径：_delete_mcp → get_http_info 抛 BaasNoActiveDevicesError →
        # 重试层折叠为 DeviceOfflineError（0 重试、稳态）；remove_mcp 按稳态返回
        # False（删除由后续全量收敛重放），不进 ERROR 通道。
        t = FakeTransport(BaasNoActiveDevicesError(status_code=503))
        with patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.WARNING):
            assert mcp_transport.remove_mcp(t, "mcp.test.server") is False
        assert len(t.calls) == 1
        time_mock.sleep.assert_not_called()
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR], (
            "offline steady state must not reach the ERROR channel on the Delete path"
        )
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("Device offline while removing MCP" in m for m in warnings), (
            "Delete offline must keep the steady-state warning channel"
        )

    def test_remove_mcp_baas_api_rejection_still_reports_failure(self, caplog):
        # 对照例：bot 级 BaasServiceError 拒绝不是离线稳态。重试层把它归一为
        # McpDeliveryReasonError(BAAS_API_ERROR)，_delete_mcp 须透传类型化 reason
        # （不被 catch-all 吞成仅类名摘要）。删除失败必须如实记为失败（False），
        # 而非被吞为成功；digest 透出 reason + 原始类名，原始 BaaS message / URL /
        # 凭据不落日志。
        t = FakeTransport(BaasServiceError("BaaS API error: bot is not active"))
        with caplog.at_level(logging.ERROR):
            assert mcp_transport.remove_mcp(t, "mcp.test.server") is False
        assert len(t.calls) == 1
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors, "bot-level BaaS rejection on the Delete path must reach the ERROR channel"
        joined = " ".join(errors)
        assert "bot is not active" not in joined, "raw BaaS message must not leak into logs"
        assert "BAAS_API_ERROR" in joined, (
            "typed reason must surface verbatim in the safe digest on the Delete path"
        )
        assert "BaasServiceError" in joined, (
            "bounded origin (original class name) must surface in the safe digest"
        )

    def test_remove_mcp_baas_transient_reports_failure_with_typed_reason(self, caplog):
        # 瞬时重试耗尽的对照例：BaasTransientServiceError 进 1+2+4 有界窗口后归一
        # 为 McpDeliveryReasonError(BAAS_TRANSIENT_ERROR, origin=
        # BaasTransientServiceError)。删除同样如实记失败（False，不被吞成功），
        # digest 透出 BAAS_TRANSIENT_ERROR 与 origin，且 raw BaaS message 不落日志。
        t = FakeTransport(BaasTransientServiceError("BaaS 503 transient: backend not ready"))
        with patch.object(mcp_transport, "time") as time_mock, \
                caplog.at_level(logging.ERROR):
            assert mcp_transport.remove_mcp(t, "mcp.test.server") is False
        assert len(t.calls) == 4, "transient failure exhausts the 1+2+4 retry window"
        assert [c.args[0] for c in time_mock.sleep.call_args_list] == [1, 2, 4]
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        joined = " ".join(errors)
        assert "BAAS_TRANSIENT_ERROR" in joined
        assert "BaasTransientServiceError" in joined
        assert "backend not ready" not in joined, "raw BaaS message must not leak into logs"


class TestRemoveMcp:
    def test_success(self):
        with patch.object(mcp_transport, "_delete_mcp") as d:
            assert mcp_transport.remove_mcp(FakeTransport(None), "x") is True
        d.assert_called_once()

    def test_failure_swallowed(self):
        with patch.object(mcp_transport, "_delete_mcp", side_effect=Exception("boom")):
            assert mcp_transport.remove_mcp(FakeTransport(None), "x") is False

    def test_non_2xx_delete_reports_failure_without_raw_body(self, caplog):
        # 设备引擎对删除返回非 2xx（如 403）不应再被 _delete_mcp 的 catch-all
        # 吞成「删除成功」(True)。_delete_mcp 把非 2xx 归一为有界 reason
        # （HTTP_4XX）并透传，remove_mcp 据安全 digest 如实记失败（False），
        # 原始 response.text（含凭据/URL）不落日志。锁定 1 次调用、不重试。
        t = FakeTransport(_resp(403, text="secret-token-xyz@example.com not allowed"))
        with patch("time.sleep") as sleep:
            with caplog.at_level(logging.ERROR):
                assert mcp_transport.remove_mcp(t, "mcp.test.server") is False

        assert len(t.calls) == 1
        sleep.assert_not_called()
        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert errors, (
            "non-2xx delete failure must reach the ERROR channel and not be swallowed as success"
        )
        joined = " ".join(errors)
        assert "secret-token-xyz@example.com" not in joined, (
            "raw response body / credentials must not leak into logs"
        )
        assert "HTTP_4XX" in joined, (
            "non-2xx delete must surface the bounded HTTP_4XX reason in the safe digest"
        )

    def test_non_typed_delete_failure_logs_a_single_error(self, caplog):
        # 一个非类型化、非离线的删除失败（如 transport 抛 KeyError/RuntimeError）经真实
        # _delete_mcp 的 catch-all 透传至 remove_mcp 的 catch-all 落 ERROR。两处都曾
        # 各记一行 ERROR 造成日志噪声；现 _delete_mcp 只透传不记，故全路径只产生一行
        # ERROR（来自 remove_mcp），且为统一的安全 digest（不落原始异常文本/凭据）。
        t = FakeTransport(RuntimeError("boom: secret-token-xyz@example.com"))
        with caplog.at_level(logging.ERROR):
            assert mcp_transport.remove_mcp(t, "mcp.test.server") is False

        errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1, (
            "non-typed delete failure must reach the ERROR channel exactly once "
            "(_delete_mcp only re-raises; remove_mcp logs the single safe digest)"
        )
        msg = errors[0]
        assert "Failed to remove MCP" in msg, (
            "the single delete-failure ERROR is owned by remove_mcp's safe digest"
        )
        assert "secret-token-xyz@example.com" not in msg, (
            "raw exception text / credentials must not leak into logs"
        )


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

    def test_non_retryable_400_raises_typed_reason(self):
        # DELETE 非 2xx、非 404（如 400/401/403）与 _create_mcp / _update_mcp 对齐，
        # 归一为有界 reason（HTTP_4XX）并透传为 McpDeliveryReasonError，不再被下方
        # catch-all 吞成 None 让 remove_mcp 误记删除成功。response.text（可能携带
        # URL/body/凭据）不进异常字符串。锁定 1 次调用、不重试。
        t = FakeTransport(_resp(400, text="bad request"))
        with patch("time.sleep") as sleep:
            with pytest.raises(McpDeliveryReasonError, match="Delete failed: 400"):
                mcp_transport._delete_mcp(t, "x")

        assert len(t.calls) == 1
        sleep.assert_not_called()

    def test_retry_exhausted_raises_typed_reason(self):
        # HTTP 500 重试耗尽归类为 McpDeliveryReasonError(HTTP_500)。_delete_mcp 必须
        # 透传该类型化 reason（不再被 catch-all 吞成 None 让 remove_mcp 误记删除成功），
        # 由 remove_mcp 据此如实记失败。锁定 1+2+4 重试窗口与透传语义。
        t = FakeTransport(_resp(500, text="err"))
        with patch("time.sleep") as sleep:
            with pytest.raises(McpDeliveryReasonError, match="HTTP_500"):
                mcp_transport._delete_mcp(t, "x")

        assert len(t.calls) == 4
        assert [call.args[0] for call in sleep.call_args_list] == [1, 2, 4]
