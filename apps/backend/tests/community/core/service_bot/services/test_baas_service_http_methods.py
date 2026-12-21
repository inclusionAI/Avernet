"""Coverage for the remaining ``BaasService`` methods that issue HTTP.

These methods use the injected ``HttpClient`` (QUALIFIER_BAAS, base_url=baas gateway).
BaasService now passes **relative paths** (e.g. ``/api/v1/bots``) to the
baas-qualified client; ``invoke_http`` uses the general-qualified client with full
absolute URLs.  Each test drives the method through :class:`LocalHttpClient` stubs
(stub the response, assert the request) and checks the success path + the path / verb
used — no network.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)
from agentclaw.community.core.service_bot.services import baas_service as baas_service_module
from agentclaw.community.core.service_bot.services.baas_service import BaasService
from agentclaw.community.plugins.local.http_client import LocalHttpClient
from agentclaw.community.plugins.local.outbound_rules import NoopOutboundRuleProvider


def _make_service() -> tuple[BaasService, LocalHttpClient]:
    http = LocalHttpClient(base_url="http://baas.test")
    service = BaasService(
        deploy_composer=ManagedDeployConfigComposer(
            storage_path=MagicMock(),
            sandbox_registry=MagicMock(),
            bot_repo=MagicMock(),
            storage_policy=NoopStoragePolicy(),
        ),
        startup_script_reader=MagicMock(**{"get_body.return_value": ""}),
        baas_api_base="http://baas.test",
        tenant="tnt",
        template_uuid="tpl",
        bot_repo=MagicMock(),
        bot_publish_repo=MagicMock(),
        system_config_service=MagicMock(),
        storage_path=MagicMock(),
        device_binding_repo=MagicMock(),
        default_ttl_minutes=10080,
        sandbox_registry=MagicMock(),
        http_client=http,
        general_http_client=LocalHttpClient(base_url=""),
        outbound_rule_provider=NoopOutboundRuleProvider(),
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
    )
    return service, http


def _resp(data) -> MagicMock:
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.json.return_value = {"code": 0, "message": "ok", "data": data}
    return r


@pytest.mark.unit
class TestBaasServiceHttpMethods:
    def test_destroy_bot(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 7}))
        result = service.destroy_bot("BOT-1", operator="op", request_id="req-1")
        assert result["publish_id"] == 7
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/destroy"
        assert call.kwargs["params"] == {"tenant": "tnt"}
        assert call.kwargs["json"] == {
            "operator": "op",
            "request_id": "req-1",
            "auto_approve_publish": True,
        }

    def test_restart_bot(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 8}))
        result = service.restart_bot("BOT-1", operator="op", request_id="req-2")
        assert result["publish_id"] == 8
        assert http.calls_to("post")[0].args[0] == "/api/v1/bots/BOT-1/restart"

    def test_upgrade_bot_uses_explicit_template_uuid(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 9}))

        result = service.upgrade_bot(
            bot_uuid="BOT-1",
            bot={
                "id": 501,
                "bot_id": "bot-1",
                "bot_name": "Bot 1",
                "entity_id": "user-1",
                "entity_type": "staff",
                "active_engine": "claude_code",
                "bot_type": "service",
            },
            owner_id="op",
            request_id="req-4",
            migration_path="/home/admin/nfs/bot-data/1/claude_code",
            template_uuid="TEMPLATE-claude-code",
        )

        assert result["publish_id"] == 9
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/update"
        assert call.kwargs["json"]["template_uuid"] == "TEMPLATE-claude-code"

    def test_get_publish_progress(self):
        service, http = _make_service()
        http.set_response("get", _resp({"status": "SUCCESS", "current_stage": "online"}))
        result = service.get_publish_progress(42, include_devices=True)
        assert result["status"] == "SUCCESS"
        call = http.calls_to("get")[0]
        assert call.args[0] == "/api/v1/publishes/42/progress"
        assert call.kwargs["params"]["tenant"] == "tnt"
        assert call.kwargs["params"]["include_devices"] == "true"

    @staticmethod
    def _http_status_error(status_code: int, text: str):
        """Build a response stub whose raise_for_status raises, like a real error."""
        import httpx

        url = f"http://baas.test/api/v1/publishes/{status_code}/progress"
        request = httpx.Request("GET", url)
        response = MagicMock()
        response.status_code = status_code
        response.text = text
        response.json.return_value = {
            "code": 404 if status_code == 404 else 500,
            "message": text,
            "data": None,
        }
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"{status_code} error", request=request, response=response
        )
        return response

    def test_get_publish_progress_404_raises_publish_not_found(self):
        """BaaS 404 PUBLISH_NOT_FOUND must surface as BaasPublishNotFoundError."""
        from agentclaw.community.core.service_bot.services.baas_service import (
            BaasPublishNotFoundError,
        )

        service, http = _make_service()
        http.set_response("get", self._http_status_error(404, "Publish not found or access denied: 1"))

        with pytest.raises(BaasPublishNotFoundError, match="BaaS publish not found: 1"):
            service.get_publish_progress(1, include_devices=True)

    def test_get_publish_progress_other_status_error_keeps_base_class(self):
        """Non-404 HTTP failures keep the base BaasServiceError contract."""
        from agentclaw.community.core.service_bot.services.baas_service import (
            BaasPublishNotFoundError,
            BaasServiceError,
        )

        service, http = _make_service()
        http.set_response("get", self._http_status_error(500, "upstream exploded"))

        with pytest.raises(BaasServiceError) as excinfo:
            service.get_publish_progress(1, include_devices=True)
        assert not isinstance(excinfo.value, BaasPublishNotFoundError)
        assert "BaaS API error: 500 - upstream exploded" in str(excinfo.value)

    def test_get_bot(self):
        service, http = _make_service()
        http.set_response("get", _resp({"bot_uuid": "BOT-1", "status": "RUNNING"}))
        result = service.get_bot("BOT-1")
        assert result["status"] == "RUNNING"
        call = http.calls_to("get")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1"
        assert call.kwargs["params"] == {"tenant": "tnt"}

    def test_get_bot_with_health_check_and_engine_type(self):
        service, http = _make_service()
        http.set_response(
            "get", _resp({"bot_uuid": "BOT-1", "devices": [{"device_uuid": "D-1"}]})
        )
        result = service.get_bot(
            "BOT-1", health_check=True, engine_type="openclaw"
        )
        assert result["devices"][0]["device_uuid"] == "D-1"
        params = http.calls_to("get")[0].kwargs["params"]
        assert params["tenant"] == "tnt"
        assert params["health_check"] == "true"
        assert params["engine_type"] == "openclaw"

    def test_get_bot_health_check_false_omits_extra_params(self):
        service, http = _make_service()
        http.set_response("get", _resp({"bot_uuid": "BOT-1"}))
        service.get_bot("BOT-1", health_check=False, engine_type="")
        # backward compatible: no extra query keys when defaults
        assert http.calls_to("get")[0].kwargs["params"] == {"tenant": "tnt"}

    def test_list_bots(self):
        service, http = _make_service()
        http.set_response("get", _resp({"total": 2, "items": [{"bot_id": "a"}, {"bot_id": "b"}]}))
        total, items = service.list_bots(page=2, page_size=10, status="ACTIVE")
        assert total == 2
        assert [b["bot_id"] for b in items] == ["a", "b"]
        call = http.calls_to("get")[0]
        assert call.args[0] == "/api/v1/bots"
        assert call.kwargs["params"] == {
            "tenant": "tnt", "page": 2, "page_size": 10, "status": "ACTIVE",
        }

    def test_get_device_by_uuid(self):
        service, http = _make_service()
        http.set_response("get", _resp({"provider_device_id": "PD-9"}))
        result = service.get_device_by_uuid("DEVICE-9")
        assert result["provider_device_id"] == "PD-9"
        assert http.calls_to("get")[0].args[0] == "/api/v1/devices/DEVICE-9"

    def test_list_devices_by_bot_uuid(self):
        service, http = _make_service()
        http.set_response("get", _resp([{"items": [{"device_id": "d1"}]}]))
        items = service.list_devices_by_bot_uuid("BOT-1", tenant="other")
        assert items == [{"device_id": "d1"}]
        call = http.calls_to("get")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/devices"
        assert call.kwargs["params"] == {"tenant": "other"}
        assert call.kwargs["timeout"] == 30.0

    def test_list_devices_by_bot_uuid_uses_request_timeout(self):
        service, http = _make_service()
        http.set_response("get", _resp([{"items": []}]))

        service.list_devices_by_bot_uuid("BOT-1", timeout=8.0)

        assert http.calls_to("get")[0].kwargs["timeout"] == 8.0

    def test_approve_publish(self):
        service, http = _make_service()
        http.set_response("post", _resp({"status": "APPROVED"}))
        result = service.approve_publish(42, operator="op", request_id="req-3", comment="lgtm")
        assert result["status"] == "APPROVED"
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/publishes/42/approve"
        assert call.kwargs["params"] == {"tenant": "tnt"}
        assert call.kwargs["json"] == {
            "operator": "op", "request_id": "req-3", "comment": "lgtm",
        }

    def test_update_device_outbound_rule(self):
        service, http = _make_service()
        http.set_response("put", _resp({}))
        rule = MagicMock()
        rule.header_operation_rules = []  # serialized to {"header_operation_rules": []}
        ok = service.update_device_outbound_rule("PAAS-1", rule)
        assert ok is True
        call = http.calls_to("put")[0]
        assert call.args[0] == "/api/v1/paas/devices/PAAS-1/outbound-rule"
        assert call.kwargs["json"] == {"header_operation_rules": []}

    @staticmethod
    def _baas_http_error(status_code: int, body: str, detail: dict | None = None):
        """Build a BaaS gateway error response carrying a JSON ``detail`` body."""
        import httpx

        request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
        response = MagicMock()
        response.status_code = status_code
        response.text = body
        response.json.return_value = (
            {"detail": detail} if detail is not None else {"code": status_code, "data": None}
        )
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            f"{status_code} error", request=request, response=response
        )
        return response

    def test_update_device_outbound_rule_502_logs_error_with_baas_error_code(self, monkeypatch):
        """Dead-device 502 (DEVICE_CONNECTION_FAILED) keeps ERROR with sanitized error_code.

        The 502 response also covers network loss of a live sandbox, so it must
        not be downgraded. Logs carry the structured BaaS ``detail.error_code``
        for triage while never echoing raw response bodies or free-form
        exception text.
        """
        from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError

        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)
        service, http = _make_service()

        baas_body = (
            '{"detail":{"error_code":"DEVICE_CONNECTION_FAILED",'
            '"message":"Physical provider not connected"}}'
        )
        http.set_response(
            "put",
            self._baas_http_error(
                502,
                baas_body,
                detail={
                    "error_code": "DEVICE_CONNECTION_FAILED",
                    "message": "Physical provider not connected",
                },
            ),
        )
        rule = MagicMock()
        rule.header_operation_rules = []

        with pytest.raises(BaasServiceError) as excinfo:
            service.update_device_outbound_rule("ARCA-DEV-1@0", rule)
        # 异常契约保持:消息仍携带状态码与原始响应体(上层按此聚合、响应用它重试)。
        assert str(excinfo.value) == f"BaaS API error: 502 - {baas_body}"

        test_logger.warning.assert_not_called()
        failure_calls = [
            call for call in test_logger.error.call_args_list
            if call.args and "baas_outbound_update_failed" in str(call.args[0])
        ]
        assert len(failure_calls) == 1
        logged = " ".join(str(arg) for arg in failure_calls[0].args)
        assert "ARCA-DEV-1@0" in logged
        assert "DEVICE_CONNECTION_FAILED" in logged
        assert "502" in logged
        # COSEC: 原始响应体(含 message 文本)不允许进日志。
        assert "Physical provider not connected" not in logged
        assert baas_body not in logged

    def test_update_device_outbound_rule_transport_error_logs_error_with_type(self, monkeypatch):
        """Transport errors (e.g. ConnectError) must remain ERROR and never leak exception text."""
        import httpx

        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)
        service, http = _make_service()

        def _refuse(*args, **kwargs):
            raise httpx.ConnectError("connection refused by baas gateway")

        http.set_override("put", _refuse)
        rule = MagicMock()
        rule.header_operation_rules = []

        with pytest.raises(httpx.ConnectError):
            service.update_device_outbound_rule("ARCA-DEV-2@0", rule)

        test_logger.warning.assert_not_called()
        failure_calls = [
            call for call in test_logger.error.call_args_list
            if call.args and "baas_outbound_update_failed" in str(call.args[0])
        ]
        assert len(failure_calls) == 1
        logged = " ".join(str(arg) for arg in failure_calls[0].args)
        assert "ARCA-DEV-2@0" in logged
        assert "ConnectError" in logged
        # COSEC: 异常文本可能携带上游回显,不进日志。
        assert "connection refused by baas gateway" not in logged

    @pytest.mark.parametrize(
        ("status_code", "error_code"),
        [
            (500, "INTERNAL_SERVER_ERROR"),
            (403, "FORBIDDEN"),
            (502, "UPSTREAM_BAD_GATEWAY"),
        ],
    )
    def test_update_device_outbound_rule_non_dead_http_errors_stay_error(
        self, monkeypatch, status_code, error_code
    ):
        """Non-dead-device HTTP errors (500, 403, or non-DEVICE_CONNECTION_FAILED 502) stay ERROR."""
        from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError

        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)
        service, http = _make_service()

        baas_body = f'{{"detail":{{"error_code":"{error_code}","message":"sensitive-detail"}}}}'
        http.set_response(
            "put",
            self._baas_http_error(
                status_code,
                baas_body,
                detail={"error_code": error_code, "message": "sensitive-detail"},
            ),
        )
        rule = MagicMock()
        rule.header_operation_rules = []

        with pytest.raises(BaasServiceError):
            service.update_device_outbound_rule("ARCA-DEV-3@0", rule)

        test_logger.warning.assert_not_called()
        failure_calls = [
            call for call in test_logger.error.call_args_list
            if call.args and "baas_outbound_update_failed" in str(call.args[0])
        ]
        assert len(failure_calls) == 1
        logged = " ".join(str(arg) for arg in failure_calls[0].args)
        assert str(status_code) in logged
        assert error_code in logged
        assert "sensitive-detail" not in logged

    def test_update_device_outbound_rule_unexpected_runtime_error_stays_error(self, monkeypatch):
        """Unexpected runtime exceptions must remain ERROR."""
        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)
        service, http = _make_service()

        def _boom(*args, **kwargs):
            raise RuntimeError("unexpected failure")

        http.set_override("put", _boom)
        rule = MagicMock()
        rule.header_operation_rules = []

        with pytest.raises(RuntimeError):
            service.update_device_outbound_rule("ARCA-DEV-4@0", rule)

        test_logger.warning.assert_not_called()
        failure_calls = [
            call for call in test_logger.error.call_args_list
            if call.args and "baas_outbound_update_failed" in str(call.args[0])
        ]
        assert len(failure_calls) == 1
        logged = " ".join(str(arg) for arg in failure_calls[0].args)
        assert "RuntimeError" in logged
        assert "unexpected failure" not in logged

    def test_append_token_uses_exact_append_path_and_jit_header(self, monkeypatch):
        service, http = _make_service()
        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)
        http.set_response("put", _resp({}))

        assert service.append_token(
            paas_device_id="dev-1@tpl-1",
            header_name="x-jit-token",
            action="set",
            token="jit-secret",
            plugin_code="jit_token",
        ) is True

        call = http.calls_to("put")[0]
        assert call.args[0] == "/api/v1/paas/devices/dev-1@tpl-1/outbound-rule?mode=append"
        assert call.kwargs["json"] == {
            "header_operation_rules": [
                {
                    "domains": [],
                    "action": "set",
                    "header_name": "x-jit-token",
                    "value": "jit-secret",
                    "placeholder": None,
                    "separator": None,
                }
            ]
        }
        assert "token_outbound_append_started" in repr(test_logger.info.call_args_list)
        assert "token_outbound_append_succeeded" in repr(test_logger.info.call_args_list)
        assert "jit-secret" not in repr(test_logger.method_calls)

    def test_append_token_rejects_unsafe_paas_device_id_before_http(self, monkeypatch):
        service, http = _make_service()
        test_logger = MagicMock()
        monkeypatch.setattr(baas_service_module, "logger", test_logger)

        with pytest.raises(ValueError, match="invalid token outbound rule"):
            service.append_token(
                paas_device_id="dev-1@../../admin",
                header_name="x-jit-token",
                action="set",
                token="jit-secret",
                plugin_code="jit_token",
            )

        assert http.calls_to("put") == []
        assert "token_outbound_append_rejected_invalid_input" in repr(
            test_logger.warning.call_args_list
        )
        assert "jit-secret" not in repr(test_logger.method_calls)

    def test_append_caller_outbound_rule_uses_exact_append_path_and_body(self):
        service, http = _make_service()
        http.set_response("put", _resp({}))
        rule = MagicMock()
        rule.header_operation_rules = [MagicMock()]
        service._outbound_rule_to_dict = MagicMock(
            return_value={"header_operation_rules": [{"header_name": "x-caller-token"}]}
        )

        assert service.append_caller_outbound_rule("dev-1@tpl-1", rule) is True

        call = http.calls_to("put")[0]
        assert call.args[0] == "/api/v1/paas/devices/dev-1@tpl-1/outbound-rule"
        assert call.kwargs["params"] == {"mode": "append"}
        assert call.kwargs["json"] == {
            "header_operation_rules": [{"header_name": "x-caller-token"}]
        }

    def test_get_http_info_uses_http_client_port(self):
        """get_http_info 走 self._http.get 而非裸 httpx。

        验证策略：
        1. stub LocalHttpClient.get，成功路径下断言 calls_to("get") 命中（证明走了 port）。
        2. monkeypatch httpx.Client.__init__ 确保整个调用路径不触碰裸 httpx。
        """
        from agentclaw.community.core.service_bot.services.baas_service import HttpConnectionInfo
        import agentclaw.community.core.service_bot.services.baas_service as baas_mod

        service, http = _make_service()

        binding = MagicMock()
        binding.device_id = "DEVICE-42"
        service._device_binding_repo.get_by_id.return_value = binding

        http.set_response(
            "get",
            _resp({"http_url": "http://192.168.1.1:20010", "token": "tok-xyz", "target": "TECLAW_b@1:20010"}),
        )

        # 替换裸 httpx.Client：调用则爆炸，证明 get_http_info 不走裸 httpx
        with pytest.MonkeyPatch.context() as mp:
            def _forbidden(*a, **kw):
                raise AssertionError("get_http_info must not use bare httpx.Client")
            mp.setattr(baas_mod.httpx, "Client", _forbidden)

            result = service.get_http_info(bind_id=1, port=20010, path="/health")

        assert isinstance(result, HttpConnectionInfo)
        assert result.http_url == "http://192.168.1.1:20010"
        assert result.token == "tok-xyz"

        # 验证请求路径和参数（相对路径，base_url 由 baas-qualified client 拼接）
        call = http.calls_to("get")[0]
        assert call.args[0] == "/api/v1/bots/DEVICE-42/http-info"
        assert call.kwargs["params"]["tenant"] == "tnt"
        assert call.kwargs["params"]["port"] == 20010
        assert call.kwargs["params"]["path"] == "/health"
        assert "device_affinity" not in call.kwargs["params"]

    def test_get_http_info_with_device_affinity(self):
        """device_affinity 存在时应包含在 params 中。"""
        service, http = _make_service()
        binding = MagicMock()
        binding.device_id = "DEVICE-99"
        service._device_binding_repo.get_by_id.return_value = binding

        http.set_response(
            "get",
            _resp({"http_url": "http://10.0.0.1:20011", "token": "tok-affinity", "target": "TECLAW_b@1:20011"}),
        )
        result = service.get_http_info(bind_id=2, port=20011, device_affinity="sticky-node-1")
        assert result.token == "tok-affinity"

        call = http.calls_to("get")[0]
        assert call.kwargs["params"]["device_affinity"] == "sticky-node-1"

    def test_get_http_info_code_nonzero_raises(self):
        """BaaS 返回 code!=0 时应抛 BaasServiceError。"""
        from agentclaw.community.core.service_bot.services.baas_service import BaasServiceError

        service, http = _make_service()
        binding = MagicMock()
        binding.device_id = "DEVICE-1"
        service._device_binding_repo.get_by_id.return_value = binding

        err_resp = MagicMock()
        err_resp.raise_for_status.return_value = None
        err_resp.json.return_value = {"code": 404, "message": "device not found", "data": None}
        http.set_response("get", err_resp)

        with pytest.raises(BaasServiceError, match="device not found"):
            service.get_http_info(bind_id=1, port=20010)


@pytest.mark.unit
def test_arca_probe_requires_the_provider_to_attest_the_exact_missing_target():
    service, http = _make_service()
    routed = "physical@8"
    response = MagicMock()
    response.status_code = 404
    response.json.return_value = {"detail": {"error_code": "DEVICE_NOT_FOUND", "context": {
        "operation": "get_device_info", "platform_type": "ARCA",
        "paas_device_id": "different@8",
    }}}
    http.set_response("get", response)

    assert service.read_arca_probe_status(routed, timeout=3) == "unknown"
    response.json.return_value["detail"]["context"]["paas_device_id"] = routed
    assert service.read_arca_probe_status(routed, timeout=3) == "unreachable"
    assert http.calls_to("get")[-1].args == ("/api/v1/paas/devices/physical@8/info",)

    response.status_code = 401
    assert service.read_arca_probe_status(routed, timeout=3) == "auth"


@pytest.mark.unit
@pytest.mark.parametrize(("command_result", "expected"), [
    ({"exit_code": 0, "stdout": '{"state":"ready"}\n200'}, "ready"),
    ({"exit_code": 0, "stdout": '{"state":"starting"}\n200'}, "starting"),
    ({"exit_code": 0, "stdout": 'invalid-json\n200'}, "unreachable"),
    ({"exit_code": 7, "stdout": "000"}, "unreachable"),
    ({"exit_code": 28, "stdout": "000"}, "unreachable"),
    ({"exit_code": 127, "stdout": ""}, "unknown"),
])
def test_present_arca_sandbox_uses_read_only_physical_readiness(command_result, expected):
    service, http = _make_service()
    info = _resp({"platform": "arca", "sandbox_id": "physical", "status": "RUNNING"})
    info.status_code = 200
    command = _resp(command_result)
    command.status_code = 200
    http.set_response("get", info)
    http.set_response("post", command)
    assert service.read_arca_probe_status("physical@8", timeout=3, info_only=True) == "unknown"
    assert not http.calls_to("post")
    assert service.read_arca_probe_status("physical@8", timeout=3) == expected
    call = http.calls_to("post")[-1]
    assert call.args == ("/api/v1/paas/devices/physical@8/commands",)
    assert "--max-time 2" in call.kwargs["json"]["cmd"]
    assert "http://127.0.0.1:20003/readiness" in call.kwargs["json"]["cmd"]


@pytest.mark.unit
@pytest.mark.parametrize(("status_code", "error_code", "operation", "platform", "route", "expected"), [
    (502, "DEVICE_CONNECTION_FAILED", "execute_command", "ARCA", "physical@8", "unreachable"),
    (404, "DEVICE_NOT_FOUND", "execute_command", "ARCA", "physical@8", "unknown"),
    (502, "DEVICE_CONNECTION_FAILED", "execute_command", "ARCA", "different@8", "unknown"),
    (502, "DEVICE_CONNECTION_FAILED", "get_device_info", "ARCA", "physical@8", "unknown"),
    (502, "DEVICE_CONNECTION_FAILED", "execute_command", "OTHER", "physical@8", "unknown"),
    (502, "PLATFORM_UNAVAILABLE", "execute_command", "ARCA", "physical@8", "unknown"),
    (504, "COMMAND_TIMEOUT", "execute_command", "ARCA", "physical@8", "unknown"),
    (401, "AUTH_FAILED", "execute_command", "ARCA", "physical@8", "auth"),
])
def test_arca_loopback_pre_exec_loss_requires_exact_physical_provider_evidence(
    status_code, error_code, operation, platform, route, expected,
):
    service, http = _make_service()
    info = _resp({"platform": "arca", "sandbox_id": "physical", "status": "RUNNING"})
    info.status_code = 200
    command = MagicMock()
    command.status_code = status_code
    command.json.return_value = {"detail": {"error_code": error_code, "context": {
        "operation": operation, "platform_type": platform, "paas_device_id": route,
    }}}
    http.set_response("get", info)
    http.set_response("post", command)
    assert service.read_arca_probe_status("physical@8", timeout=3) == expected
