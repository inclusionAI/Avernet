"""Tests for BaasService.get_bot_start_progress error classification.

The start-progress endpoint must distinguish "device/daemon not ready yet"
(retryable) from "Bot is gone/failed" (terminal). AgentClaw's LocalProgressService
depends on these typed errors to synthesize a 0% waiting payload.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasService,
    _is_local_start_progress_failure,
    _is_terminal_start_progress_bot_response,
)
from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from agentclaw.community.plugins.local.http_client import LocalHttpClient
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)


@pytest.fixture
def http():
    return LocalHttpClient(base_url="http://baas.fake")


@pytest.fixture
def baas_service(http):
    return BaasService(
        deploy_composer=ManagedDeployConfigComposer(
            storage_path=MagicMock(),
            sandbox_registry=MagicMock(),
            bot_repo=MagicMock(),
            storage_policy=NoopStoragePolicy(),
        ),
        startup_script_reader=MagicMock(**{"get_body.return_value": ""}),
        baas_api_base="http://baas.fake",
        tenant="team_claw",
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


def _ok(data: dict) -> MagicMock:
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"code": 0, "data": data}
    return response


def _err(status_code: int, body: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = status_code
    response.text = str(body)
    response.raise_for_status.side_effect = httpx.HTTPStatusError(
        message=str(status_code),
        request=httpx.Request("GET", "http://baas.fake/x"),
        response=httpx.Response(
            status_code=status_code,
            json=body,
            request=httpx.Request("GET", "http://baas.fake/x"),
        ),
    )
    return response


def _facade_error(platform_type: str) -> dict:
    return {
        "detail": {
            "error": "NOT_IMPLEMENTED",
            "message": "Facade operation failed",
            "context": {
                "operation": "fetch_start_progress",
                "platform_type": platform_type,
                "paas_device_id": "dev--machine--user",
            },
        }
    }


def test_start_progress_passes_through_success(baas_service, http):
    http.set_response("get", _ok({"progress": "35", "status": "downloading"}))

    data = baas_service.get_bot_start_progress("bot-1", device_affinity="owner")

    assert data == {"progress": "35", "status": "downloading"}


@pytest.mark.parametrize("code", ["BOT_NOT_FOUND", "BOT_RELEASED", "BOT_FAILED"])
def test_start_progress_terminal_bot_404_is_typed(baas_service, http, code):
    http.set_response("get", _err(404, {"detail": {"error": code}}))

    with pytest.raises(BaasBotNotFoundError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_no_active_devices_is_waiting(baas_service, http):
    http.set_response("get", _err(404, {"detail": {"error": "NO_ACTIVE_DEVICES"}}))

    with pytest.raises(BaasNoActiveDevicesError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_no_devices_is_waiting(baas_service, http):
    http.set_response("get", _err(404, {"detail": {"error": "NO_DEVICES_FOUND"}}))

    with pytest.raises(BaasNoDevicesFoundError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_local_facade_failure_is_transient(baas_service, http):
    http.set_response("get", _err(501, _facade_error("LOCAL")))

    with pytest.raises(BaasTransientServiceError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_non_local_platform_is_terminal(baas_service, http):
    http.set_response("get", _err(501, _facade_error("ARCA")))

    with pytest.raises(BaasServiceError) as exc_info:
        baas_service.get_bot_start_progress("bot-1")

    assert not isinstance(exc_info.value, BaasTransientServiceError)


def test_start_progress_command_timeout_is_transient(baas_service, http):
    http.set_response("get", _err(504, {"detail": {"error": "COMMAND_TIMEOUT"}}))

    with pytest.raises(BaasTransientServiceError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_service_unavailable_is_transient(baas_service, http):
    http.set_response("get", _err(503, {"detail": "unavailable"}))

    with pytest.raises(BaasTransientServiceError):
        baas_service.get_bot_start_progress("bot-1")


def test_start_progress_internal_error_is_terminal(baas_service, http):
    http.set_response("get", _err(500, {"detail": {"error": "INTERNAL_ERROR"}}))

    with pytest.raises(BaasServiceError) as exc_info:
        baas_service.get_bot_start_progress("bot-1")

    assert not isinstance(exc_info.value, BaasTransientServiceError)


def test_start_progress_transport_failure_is_transient(baas_service):
    baas_service._http = MagicMock()
    baas_service._http.get.side_effect = httpx.ConnectError("offline")

    with pytest.raises(BaasTransientServiceError):
        baas_service.get_bot_start_progress("bot-1")


def _raw_response(status_code: int, *, json_body: object = None, text: str = "") -> httpx.Response:
    request = httpx.Request("GET", "http://baas.fake/x")
    if json_body is not None:
        return httpx.Response(status_code, json=json_body, request=request)
    return httpx.Response(status_code, text=text, request=request)


def test_local_start_progress_helper_rejects_non_501():
    assert _is_local_start_progress_failure(_raw_response(500, json_body={})) is False


def test_local_start_progress_helper_handles_malformed_payloads():
    assert _is_local_start_progress_failure(_raw_response(501, text="not-json")) is False
    assert _is_local_start_progress_failure(_raw_response(501, json_body=["unexpected"])) is False
    assert _is_local_start_progress_failure(_raw_response(501, json_body={"detail": "nope"})) is False
    assert (
        _is_local_start_progress_failure(
            _raw_response(501, json_body={"detail": {"error": "NOT_IMPLEMENTED", "context": []}})
        )
        is False
    )


def test_terminal_start_progress_helper_handles_malformed_payloads():
    assert _is_terminal_start_progress_bot_response(_raw_response(404, text="not-json")) is False
    assert _is_terminal_start_progress_bot_response(_raw_response(404, json_body=["unexpected"])) is False
    assert _is_terminal_start_progress_bot_response(_raw_response(404, json_body={"detail": "nope"})) is False
