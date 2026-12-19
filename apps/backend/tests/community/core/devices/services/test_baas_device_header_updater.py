"""Unit tests for BaasDeviceHeaderUpdater error classification.

The typed ``BaasBotNotFoundError`` (the structured 404 BOT_NOT_FOUND
contract) must pass through ``update`` un-wrapped so token hot-update callers
can treat it as a non-retryable skip, while every other failure keeps the
generic ``BaasDeviceHeaderUpdateError`` wrapping.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from agentclaw.community.core.devices.errors import DeviceServiceError
from agentclaw.community.core.devices.models import AllocatedDevice
from agentclaw.community.core.devices.services.baas_device_header_updater import (
    BaasDeviceHeaderUpdateError,
    BaasDeviceHeaderUpdater,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasServiceError,
)


def _updater(baas_service: MagicMock) -> BaasDeviceHeaderUpdater:
    return BaasDeviceHeaderUpdater(
        baas_service,
        bot_query=None,
        template_service=None,
        secret_resolver=None,
        theta_master_key_secret="",
    )


def _device() -> AllocatedDevice:
    return AllocatedDevice(
        device_id="BOT-xyz",
        device_provider="baas",
        device_props={
            "bolt_id": "bot-1",
            "entity_id": "owner-1",
            "engine_type": "openclaw",
        },
    )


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
        updater = _updater(baas)

        with patch(
            "agentclaw.community.core.devices.services.baas_device_header_updater.logger"
        ) as spy:
            with pytest.raises(BaasBotNotFoundError) as raised:
                updater.update(
                    device=_device(),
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
        updater = _updater(baas)

        with patch(
            "agentclaw.community.core.devices.services.baas_device_header_updater.logger"
        ) as spy:
            with pytest.raises(DeviceServiceError) as raised:
                updater.update(
                    device=_device(),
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
        updater = _updater(baas)

        with pytest.raises(BaasDeviceHeaderUpdateError) as raised:
            updater.update(
                device=_device(),
                agent_pass_token="token",
                agent_code="",
                active_only=True,
            )

        assert "500" in str(raised.value)
        assert not isinstance(raised.value, BaasBotNotFoundError)
