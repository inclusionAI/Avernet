"""Unit tests for BaasService.list_devices_by_bot_uuid.

Mirror of the get_ws_info_by-bot_uuid contract suite: the structured 404
BOT_NOT_FOUND response is an expected business state and must surface as the
typed ``BaasBotNotFoundError`` at INFO level, while every other failure keeps
the generic ``BaasServiceError`` at ERROR level.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
    ManagedDeployConfigComposer,
)
from agentclaw.community.core.service_bot.services.baas_service import (
    BaasBotNotFoundError,
    BaasService,
    BaasServiceError,
)
from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
    NoopStoragePolicy,
)


def _make_service(http_client: MagicMock) -> BaasService:
    return BaasService(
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
        http_client=http_client,
        general_http_client=MagicMock(),
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
        outbound_rule_provider=MagicMock(),
    )


def _make_service_raising(status_code: int, body: str) -> BaasService:
    """BaasService whose HTTP client raises an HTTPStatusError."""
    request = httpx.Request("GET", "http://baas.test/api/v1/bots/BOT-xyz/devices")
    response = httpx.Response(status_code, request=request, text=body)
    err = httpx.HTTPStatusError(f"{status_code}", request=request, response=response)
    http_resp = MagicMock()
    http_resp.raise_for_status.side_effect = err
    http_client = MagicMock()
    http_client.get.return_value = http_resp
    return _make_service(http_client=http_client)


def _list_devices_logged_calls(spy: MagicMock, level: str) -> list:
    """list_devices_by_bot_uuid log calls at the given level."""
    return [
        c for c in getattr(spy, level).call_args_list
        if c.args and "list_devices_by_bot_uuid" in str(c.args[0])
    ]


@pytest.mark.unit
class TestListDevicesByBotUuid:
    """Tests for BaasService.list_devices_by_bot_uuid."""

    def test_success_returns_items(self):
        http_resp = MagicMock()
        http_resp.raise_for_status = MagicMock()
        http_resp.json.return_value = {
            "code": 0,
            "data": [{"items": [{"device_uuid": "DEV-1"}]}],
        }
        http_client = MagicMock()
        http_client.get.return_value = http_resp
        service = _make_service(http_client)

        result = service.list_devices_by_bot_uuid(bot_uuid="BOT-xyz")

        assert result == [{"device_uuid": "DEV-1"}]

    def test_404_bot_not_found_logs_info_raises_typed(self):
        """Structured 404 BOT_NOT_FOUND (bot record is gone) is an expected
        business state: raises BaasBotNotFoundError at INFO."""
        body = (
            '{"detail":{"error_code":"BOT_NOT_FOUND",'
            '"message":"Bot not found: BOT-xyz"}}'
        )
        service = _make_service_raising(404, body)
        with patch(
            "agentclaw.community.core.service_bot.services.baas_service.logger"
        ) as spy:
            with pytest.raises(BaasBotNotFoundError) as raised:
                service.list_devices_by_bot_uuid(bot_uuid="BOT-xyz")

        assert "BOT-xyz" in str(raised.value)
        assert _list_devices_logged_calls(spy, "info"), "404 should log at INFO"
        assert not _list_devices_logged_calls(spy, "error"), (
            "404 must NOT log at ERROR"
        )

    def test_404_without_bot_not_found_contract_keeps_generic_error(self):
        """A 404 that is not the structured BOT_NOT_FOUND contract keeps the
        generic error handling (ERROR log + bare BaasServiceError)."""
        body = '{"detail":{"error_code":"TENANT_MISMATCH"}}'
        service = _make_service_raising(404, body)
        with patch(
            "agentclaw.community.core.service_bot.services.baas_service.logger"
        ) as spy:
            with pytest.raises(BaasServiceError) as raised:
                service.list_devices_by_bot_uuid(bot_uuid="BOT-xyz")

        assert not isinstance(raised.value, BaasBotNotFoundError)
        assert _list_devices_logged_calls(spy, "error"), (
            "non-BOT_NOT_FOUND 404 must keep the ERROR log"
        )

    def test_500_keeps_generic_error(self):
        service = _make_service_raising(500, "Internal Server Error")
        with patch(
            "agentclaw.community.core.service_bot.services.baas_service.logger"
        ) as spy:
            with pytest.raises(BaasServiceError) as raised:
                service.list_devices_by_bot_uuid(bot_uuid="BOT-xyz")

        assert not isinstance(raised.value, BaasBotNotFoundError)
        assert _list_devices_logged_calls(spy, "error")

    def test_transport_error_wraps_as_generic_error(self):
        """Transport-layer failures keep the generic BaasServiceError contract."""
        http_client = MagicMock()
        http_client.get.side_effect = httpx.ConnectError("connection refused")
        service = _make_service(http_client)

        with pytest.raises(BaasServiceError) as raised:
            service.list_devices_by_bot_uuid(bot_uuid="BOT-xyz")

        assert not isinstance(raised.value, BaasBotNotFoundError)
