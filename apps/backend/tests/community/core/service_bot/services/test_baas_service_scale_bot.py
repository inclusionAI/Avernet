from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasService,
    BaasServiceError,
)
from agentclaw.community.plugins.local.http_client import LocalHttpClient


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
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
        outbound_rule_provider=MagicMock(),
    )
    return service, http


def _resp(data) -> MagicMock:
    r = MagicMock()
    r.raise_for_status.return_value = None
    r.json.return_value = {"code": 0, "message": "ok", "data": data}
    return r


@pytest.mark.unit
class TestBaasServiceScaleBot:
    def test_scale_bot_success(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 9, "target_count": 3}))

        result = service.scale_bot(
            bot_uuid="BOT-1",
            owner_id="op",
            request_id="req-1",
            target_count=3,
        )

        assert result["publish_id"] == 9
        assert result["target_count"] == 3
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/scale"
        assert call.kwargs["params"] == {"tenant": "tnt"}
        assert call.kwargs["json"] == {
            "target_count": 3,
            "operator": "op",
            "request_id": "req-1",
            "auto_approve_publish": False,
        }

    def test_scale_bot_sends_optional_image_config(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 9}))

        service.scale_bot(
            bot_uuid="BOT-1",
            owner_id="op",
            request_id="req-1",
            target_count=3,
            config={
                "deploy_config": {"docker_image": "registry/arca:v2"},
            },
        )

        assert http.calls_to("post")[0].kwargs["json"]["config"] == {
            "deploy_config": {
                "docker_image": "registry/arca:v2",
            },
        }

    @pytest.mark.parametrize(
        ("bot_uuid", "owner_id", "request_id", "target_count", "match"),
        [
            ("", "op", "req-1", 3, "bot_uuid is required"),
            ("BOT-1", "", "req-1", 3, "owner_id is required"),
            ("BOT-1", "op", "", 3, "request_id is required"),
            ("BOT-1", "op", "req-1", 0, "target_count must be greater than 0"),
        ],
    )
    def test_scale_bot_invalid_args(self, bot_uuid, owner_id, request_id, target_count, match):
        service, _ = _make_service()
        with pytest.raises(BaasServiceError, match=match):
            service.scale_bot(
                bot_uuid=bot_uuid,
                owner_id=owner_id,
                request_id=request_id,
                target_count=target_count,
            )

    def test_scale_bot_http_status_error_passthrough(self):
        err_response = MagicMock()
        err_response.status_code = 500
        err_response.text = "internal"
        response = MagicMock()
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500", request=MagicMock(), response=err_response
        )

        service, http = _make_service()
        http.set_response("post", response)

        with pytest.raises(httpx.HTTPStatusError):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-1",
                target_count=3,
            )

    def test_scale_bot_business_error_wrapped_by_post_helper(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"code": 1, "message": "boom"}

        service, http = _make_service()
        http.set_response("post", response)

        with pytest.raises(BaasServiceError, match="boom"):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-1",
                target_count=3,
            )

    def test_scale_bot_http_client_send_hook_error_passthrough(self):
        service, http = _make_service()
        http.set_override(
            "post",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("Error in httpx send hook")),
        )

        with pytest.raises(RuntimeError, match="Error in httpx send hook"):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-1",
                target_count=3,
            )

    def test_scale_bot_logs_structured_outbound_and_redacts_secrets(self, caplog):
        import logging

        service, http = _make_service()
        http.set_response(
            "post",
            _resp(
                {
                    "bot_uuid": "BOT-1",
                    "publish_id": 9,
                    "target_count": 3,
                    "request_id": "req-log-1",
                    "status": "SCALING",
                    "devices": [{"device_uuid": "DEV-1"}, {"device_uuid": "DEV-2"}],
                    "access_token": "<dummy-access-token>",
                    "authorization": "Bearer auth-resp-val",
                    "cookie": "sid=cook-resp-val",
                    "password": "<dummy-password>",
                    "credential": "<dummy-credential>",
                    "session_token": "<dummy-session-token>",
                    "bot": {
                        "bot_uuid": "BOT-1",
                        "extra_config": {
                            "after_create_cmd_hook": "echo internal-hook-secret",
                            "outbound_rules": {
                                "header_rules": [
                                    {
                                        "domains": ["model.example.test"],
                                        "action": "set",
                                        "header_name": "Authorization",
                                        "value": "Bearer live-model-placeholder",
                                    },
                                    {
                                        "domains": ["langfuse.example.test"],
                                        "action": "replace",
                                        "header_name": "Authorization",
                                        "value": "Basic bGFuZ2Z1c2UtcGxhY2Vob2xkZXI=",
                                    },
                                    {
                                        "domains": ["aix.example.test"],
                                        "action": "set",
                                        "header_name": "X-Internal-Token",
                                        "value": "aix-internal-placeholder",
                                    },
                                    {
                                        "domains": ["cookie.example.test"],
                                        "action": "set",
                                        "header_name": "Cookie",
                                        "value": "sid=header-cookie-placeholder",
                                    },
                                ]
                            },
                        },
                    },
                }
            ),
        )

        with caplog.at_level(logging.INFO):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-log-1",
                target_count=3,
                auto_approve_publish=True,
                config={
                    "deploy_config": {
                        "docker_image": "registry/arca:v2",
                        "sessionKey": "sess-key-plain-1",
                        "session_key": "sess-key-plain-2",
                        "session_id": "sess-id-plain-3",
                        "config_key": "deploy-cfg-key-plain",
                        "idempotency_key": "idem-key-plain-5",
                        "api_secret": "<dummy-api-secret>",
                        "api_key": "<dummy-api-key>",
                        "outbound_rules": {
                            "header_rules": [
                                {
                                    "header_name": "Authorization",
                                    "value": "Bearer dummy-outbound",
                                }
                            ]
                        },
                    }
                },
            )

        assert "baas.scale_bot.request" in caplog.text
        assert "baas.scale_bot.succeeded" in caplog.text
        assert "response_summary=" in caplog.text
        assert "'device_count': 2" in caplog.text
        assert "req-log-1" in caplog.text
        assert "BOT-1" in caplog.text
        assert "baas_publish_id=9" in caplog.text
        assert "registry/arca:v2" in caplog.text
        assert "elapsed_ms=" in caplog.text
        assert "[REDACTED]" in caplog.text
        # Non-sensitive diagnostic identifiers in request config must stay readable.
        for preserved in (
            "sess-key-plain-1",
            "sess-key-plain-2",
            "sess-id-plain-3",
            "deploy-cfg-key-plain",
            "idem-key-plain-5",
        ):
            assert preserved in caplog.text
        # Nested SecBaaS bot config and all credential values must never appear in logs.
        for forbidden in (
            "extra_config",
            "header_rules",
            "after_create_cmd_hook",
            "internal-hook-secret",
            "live-model-placeholder",
            "bGFuZ2Z1c2UtcGxhY2Vob2xkZXI=",
            "aix-internal-placeholder",
            "header-cookie-placeholder",
            "dummy-outbound",
            "<dummy-access-token>",
            "auth-resp-val",
            "cook-resp-val",
            "<dummy-password>",
            "<dummy-credential>",
            "<dummy-session-token>",
            "<dummy-api-secret>",
            "<dummy-api-key>",
        ):
            assert forbidden not in caplog.text

    def test_scale_bot_failure_logs_redacted_without_raw_error_body(self, caplog):
        import logging

        err_response = MagicMock()
        err_response.status_code = 502
        err_response.text = "Authorization: Bearer tok-upstream-err-val"
        response = MagicMock()
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "502", request=MagicMock(), response=err_response
        )
        service, http = _make_service()
        http.set_response("post", response)

        with caplog.at_level(logging.INFO):
            with pytest.raises(httpx.HTTPStatusError):
                service.scale_bot(
                    bot_uuid="BOT-1",
                    owner_id="op",
                    request_id="req-log-2",
                    target_count=3,
                )

        assert "baas.scale_bot.request" in caplog.text
        assert "baas.scale_bot.failed" in caplog.text
        assert "status=502" in caplog.text
        assert "tok-upstream-err-val" not in caplog.text

    def test_mask_scale_credentials_preserves_diagnostic_keys_and_masks_headers(self):
        sanitized = BaasService._mask_scale_credentials(
            {
                "docker_image": "registry/arca:v2",
                "sessionKey": "skey-1",
                "session_key": "skey-2",
                "session_id": "sid-1",
                "config_key": "ck-1",
                "idempotency_key": "idem-1",
                "outbound_rules": {
                    "header_rules": [
                        {"header_name": "Authorization", "value": "Bearer h-1"}
                    ]
                },
                "header_rules": [
                    {"header_name": "Cookie", "value": "sid=c-h-1"}
                ],
                "custom_rules": [
                    {
                        "domains": ["a.test"],
                        "action": "set",
                        "header_name": "Authorization",
                        "value": "raw-auth-placeholder",
                    },
                    {
                        "name": "X-Internal-Token",
                        "value": "raw-tok-placeholder",
                    },
                    {
                        "key": "LANGFUSE_AUTH",
                        "value": "raw-lf-placeholder",
                    },
                    {
                        "header_name": "X-Request-Id",
                        "value": "req-plain-1",
                    },
                ],
                "auth_strings": [
                    "Bearer raw-bearer-placeholder",
                    "Basic raw-basic-placeholder",
                    "BasicConfig",
                ],
                "items": [
                    {
                        "cookie": "c-val",
                        "sessionKey": "skey-nested",
                        "session_id": "sid-nested",
                        "ok": 1,
                    }
                ],
                "pair": (
                    {"password": "p-val", "api_key": "k-val", "config_key": "ck-nested"},
                    "safe",
                ),
            }
        )
        assert sanitized == {
            "docker_image": "registry/arca:v2",
            "sessionKey": "skey-1",
            "session_key": "skey-2",
            "session_id": "sid-1",
            "config_key": "ck-1",
            "idempotency_key": "idem-1",
            "outbound_rules": "[REDACTED]",
            "header_rules": "[REDACTED]",
            "custom_rules": [
                {
                    "domains": ["a.test"],
                    "action": "set",
                    "header_name": "Authorization",
                    "value": "[REDACTED]",
                },
                {
                    "name": "X-Internal-Token",
                    "value": "[REDACTED]",
                },
                {
                    "key": "LANGFUSE_AUTH",
                    "value": "[REDACTED]",
                },
                {
                    "header_name": "X-Request-Id",
                    "value": "req-plain-1",
                },
            ],
            "auth_strings": [
                "[REDACTED]",
                "[REDACTED]",
                "BasicConfig",
            ],
            "items": [
                {
                    "cookie": "[REDACTED]",
                    "sessionKey": "skey-nested",
                    "session_id": "sid-nested",
                    "ok": 1,
                }
            ],
            "pair": (
                {
                    "password": "[REDACTED]",
                    "api_key": "[REDACTED]",
                    "config_key": "ck-nested",
                },
                "safe",
            ),
        }

    def test_summarize_scale_response_projects_only_non_sensitive_fields(self):
        assert BaasService._summarize_scale_response("not-a-dict") == {}
        assert BaasService._summarize_scale_response(
            {
                "bot_uuid": "BOT-1",
                "publish_id": 12,
                "target_count": 2,
                "device_count": 2,
                "bot": {"extra_config": {"outbound_rules": {"header_rules": []}}},
            }
        ) == {
            "bot_uuid": "BOT-1",
            "publish_id": 12,
            "target_count": 2,
            "device_count": 2,
        }

    def test_scale_bot_malformed_envelope_raises_baas_api_response_error(self):
        from agentclaw.community.core.service_bot.services.baas_api_response import (
            BaasApiResponseError,
        )

        service, http = _make_service()
        bad_json_resp = MagicMock()
        bad_json_resp.raise_for_status.return_value = None
        bad_json_resp.json.side_effect = ValueError("bad json")
        http.set_response("post", bad_json_resp)
        with pytest.raises(BaasApiResponseError, match="invalid JSON"):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-bad-1",
                target_count=2,
            )

        non_dict_resp = MagicMock()
        non_dict_resp.raise_for_status.return_value = None
        non_dict_resp.json.return_value = ["not-a-dict"]
        http.set_response("post", non_dict_resp)
        with pytest.raises(BaasApiResponseError, match="invalid response envelope"):
            service.scale_bot(
                bot_uuid="BOT-1",
                owner_id="op",
                request_id="req-bad-2",
                target_count=2,
            )


@pytest.mark.unit
class TestBaasServiceStopBot:
    def test_stop_bot_success(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 10, "status": "STOPPING"}))

        result = service.stop_bot(
            bot_uuid="BOT-1",
            operator="op",
            request_id="req-stop-1",
            auto_approve_publish=False,
        )

        assert result["publish_id"] == 10
        assert result["status"] == "STOPPING"
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/stop"
        assert call.kwargs["params"] == {"tenant": "tnt"}
        assert call.kwargs["json"] == {
            "operator": "op",
            "request_id": "req-stop-1",
            "auto_approve_publish": False,
        }

    def test_stop_bot_auto_approve_publish(self):
        service, http = _make_service()
        http.set_response("post", _resp({"bot_uuid": "BOT-1", "publish_id": 11, "status": "STOPPING"}))

        result = service.stop_bot(
            bot_uuid="BOT-1",
            operator="op",
            request_id="req-stop-2",
            auto_approve_publish=True,
        )

        assert result["publish_id"] == 11
        call = http.calls_to("post")[0]
        assert call.args[0] == "/api/v1/bots/BOT-1/stop"
        assert call.kwargs["params"] == {"tenant": "tnt"}
        assert call.kwargs["json"]["auto_approve_publish"] is True

    def test_stop_bot_http_status_error_wrapped(self):
        err_response = MagicMock()
        err_response.status_code = 500
        err_response.text = "internal"
        response = MagicMock()
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500", request=MagicMock(), response=err_response
        )

        service, http = _make_service()
        http.set_response("post", response)

        with pytest.raises(BaasServiceError, match="BaaS API error: 500 - internal"):
            service.stop_bot(
                bot_uuid="BOT-1",
                operator="op",
                request_id="req-stop-3",
            )

    def test_stop_bot_business_error_wrapped_by_post_helper(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"code": 1, "message": "boom"}

        service, http = _make_service()
        http.set_response("post", response)

        with pytest.raises(BaasServiceError, match="boom"):
            service.stop_bot(
                bot_uuid="BOT-1",
                operator="op",
                request_id="req-stop-4",
            )


    def test_stop_bot_other_error_wrapped(self):
        service, http = _make_service()
        http.set_override(
            "post",
            lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("send hook failed")),
        )

        with pytest.raises(BaasServiceError, match="Failed to stop bot in BaaS: send hook failed"):
            service.stop_bot(
                bot_uuid="BOT-1",
                operator="op",
                request_id="req-stop-5",
            )
