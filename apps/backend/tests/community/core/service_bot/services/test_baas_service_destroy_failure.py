"""Failure-branch tests for BaasService.destroy_bot.

destroy_bot POSTs to the BaaS ``destroy`` endpoint; on a non-200 HTTP status,
a non-zero BaaS business code, or any other client error it must not crash —
it surfaces a structured BaasServiceError instead of returning success. These
tests drive it through the injected :class:`LocalHttpClient` (stub the response,
assert the request) so the failure handling is exercised without any network.
"""
from __future__ import annotations

import logging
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
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotDestroyInProgressError,
    BaasBotNotFoundError,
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


@pytest.mark.unit
class TestDestroyBotFailure:
    def test_http_status_error_returns_structured_failure_not_success(self):
        err_response = MagicMock()
        err_response.status_code = 500
        err_response.text = "internal"
        response = MagicMock()
        response.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500", request=MagicMock(), response=err_response
        )

        service, http = _make_service()
        http.set_response("post", response)
        with pytest.raises(BaasServiceError, match="500"):
            service.destroy_bot("bot-1", operator="op", request_id="req-123456")

    def test_baas_business_error_code_returns_structured_failure(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"code": 1, "message": "boom"}

        service, http = _make_service()
        http.set_response("post", response)
        with pytest.raises(BaasServiceError, match="boom"):
            service.destroy_bot("bot-1", operator="op", request_id="req-123456")

    def test_generic_exception_wrapped_as_baas_error(self):
        response = MagicMock()
        response.raise_for_status.return_value = None
        response.json.side_effect = ValueError("bad json")

        service, http = _make_service()
        http.set_response("post", response)
        with pytest.raises(BaasServiceError, match="Failed to destroy bot"):
            service.destroy_bot("bot-1", operator="op", request_id="req-123456")


def _http_status_error(status: int, *, json_body=None, text=""):
    """Build a real httpx.HTTPStatusError with a concrete response object."""
    response = httpx.Response(
        status,
        request=httpx.Request("POST", "http://baas.test/api/v1/bots/b/destroy"),
        json=json_body,
        text=text if not json_body else None,
    )
    return httpx.HTTPStatusError(
        f"{status} error", request=response.request, response=response
    )


@pytest.mark.unit
class TestDestroyBotInProgressClassification:
    """400 INVALID_REQUEST "Bot is already being destroyed" classification.

    The BaaS side fires this 400 whenever a duplicate/concurrent destroy hits
    a Bot already in DESTROYING state (an expected state guard — see Dima
    2026112400120909773). It must be classified like the 404 branch: an INFO
    case line plus a typed error, never an ERROR log (which fed CDO noise).
    Every other 400 keeps the generic ERROR + BaasServiceError path.
    """

    def test_destroy_in_progress_400_is_info_plus_typed_error(self, caplog):
        error = _http_status_error(
            400,
            json_body={
                "detail": {
                    "error_code": "INVALID_REQUEST",
                    "message": "Bot is already being destroyed",
                }
            },
        )
        response = MagicMock()
        response.raise_for_status.side_effect = error

        service, http = _make_service()
        http.set_response("post", response)
        with caplog.at_level("DEBUG"):
            with pytest.raises(BaasBotDestroyInProgressError) as excinfo:
                service.destroy_bot("bot-1", operator="op", request_id="req-123456")

        # Typed error is a BaasServiceError subclass: existing except clauses
        # keep working unchanged.
        assert isinstance(excinfo.value, BaasServiceError)
        assert "already in progress" in str(excinfo.value)
        # INFO case line records the concurrent-destroy outcome with the target.
        info_records = [
            record
            for record in caplog.records
            if record.levelno == logging.INFO
            and "already in progress" in record.getMessage()
        ]
        assert info_records, "expected an INFO case line for the suppressed destroy"
        assert "bot-1" in info_records[-1].getMessage()
        # Nothing is written to the log at any level in this scenario with ERROR
        # severity, and the raw error response body must not be logged anywhere.
        assert not [
            record for record in caplog.records if record.levelno == logging.ERROR
        ]
        assert not [
            record
            for record in caplog.records
            if "Bot is already being destroyed" in record.getMessage()
        ]

    def test_other_invalid_request_400_stays_generic_error(self, caplog):
        error = _http_status_error(
            400,
            json_body={
                "detail": {
                    "error_code": "INVALID_REQUEST",
                    "message": "operator is required",
                }
            },
        )
        response = MagicMock()
        response.raise_for_status.side_effect = error

        service, http = _make_service()
        http.set_response("post", response)
        with caplog.at_level("DEBUG"):
            with pytest.raises(BaasServiceError) as excinfo:
                service.destroy_bot("bot-1", operator="op", request_id="req-123456")

        assert not isinstance(excinfo.value, BaasBotDestroyInProgressError)
        assert "BaaS API error: 400" in str(excinfo.value)
        assert [
            record
            for record in caplog.records
            if record.levelno == logging.ERROR and "HTTP error: 400" in record.getMessage()
        ]

    def test_unrelated_error_code_400_stays_generic_error(self, caplog):
        error = _http_status_error(
            400,
            json_body={"detail": {"error_code": "VALIDATION_FAILED", "message": "x"}},
        )
        response = MagicMock()
        response.raise_for_status.side_effect = error

        service, http = _make_service()
        http.set_response("post", response)
        with pytest.raises(BaasServiceError, match="BaaS API error: 400"):
            service.destroy_bot("bot-1", operator="op", request_id="req-123456")

    def test_malformed_400_body_stays_generic_error(self, caplog):
        error = _http_status_error(400, text="not-json")
        response = MagicMock()
        response.raise_for_status.side_effect = error

        service, http = _make_service()
        http.set_response("post", response)
        with pytest.raises(BaasServiceError, match="BaaS API error: 400"):
            service.destroy_bot("bot-1", operator="op", request_id="req-123456")

    def test_bot_not_found_404_classification_snapshot(self, caplog):
        """Contract snapshot: the pre-existing idempotent 404 branch is intact."""
        error = _http_status_error(
            404, json_body={"detail": {"error_code": "BOT_NOT_FOUND"}}
        )
        response = MagicMock()
        response.raise_for_status.side_effect = error

        service, http = _make_service()
        http.set_response("post", response)
        with caplog.at_level("DEBUG"):
            with pytest.raises(BaasBotNotFoundError):
                service.destroy_bot("bot-1", operator="op", request_id="req-123456")

        assert not [
            record for record in caplog.records if record.levelno == logging.ERROR
        ]
