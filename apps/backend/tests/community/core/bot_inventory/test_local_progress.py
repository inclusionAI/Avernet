"""Tests for LocalProgressService's "not started" default payload.

BaaS keeps ``progress`` required; AgentClaw synthesizes ``progress="0"`` plus a
``state``/``message`` only for explicit waiting states so the local Bot panel
can render 0% instead of an error.
"""

from __future__ import annotations

import pytest

from agentclaw.community.core.bot_inventory.errors import BotInventoryUpstreamError
from agentclaw.community.core.bot_inventory.local_progress import (
    LocalProgressService,
    WAITING_DAEMON_MESSAGE,
    WAITING_DAEMON_STATE,
    WAITING_DEVICE_MESSAGE,
    WAITING_DEVICE_STATE,
)
from agentclaw.community.core.service_bot.baas_service_errors import (
    BaasBotNotFoundError,
    BaasNoActiveDevicesError,
    BaasNoDevicesFoundError,
    BaasServiceError,
    BaasTransientServiceError,
)


class _Workflow:
    def __init__(self, bot: dict):
        self._bot = bot

    def get_bot(self, *, bot_id: str, owner_id: str, header_space_id: str | None):
        return self._bot


class _Provider:
    def __init__(self, result=None, error: Exception | None = None):
        self._result = result
        self._error = error
        self.calls: list[dict] = []

    def get_bot_start_progress(
        self, bot_uuid: str, tenant: str = "", device_affinity: str | None = None
    ):
        self.calls.append(
            {
                "bot_uuid": bot_uuid,
                "tenant": tenant,
                "device_affinity": device_affinity,
            }
        )
        if self._error is not None:
            raise self._error
        return self._result


def _service(bot: dict, provider: _Provider) -> LocalProgressService:
    return LocalProgressService(_Workflow(bot), provider)


def test_missing_device_returns_waiting_device_without_upstream_call():
    provider = _Provider(result={"progress": "35"})

    data = _service({"device_id": None}, provider).get(
        bot_id="bot-1", owner_id="owner-1", header_space_id=None
    )

    assert data == {
        "progress": "0",
        "state": WAITING_DEVICE_STATE,
        "message": WAITING_DEVICE_MESSAGE,
    }
    assert provider.calls == []


def test_success_payload_is_passed_through():
    provider = _Provider(result={"progress": "35", "status": "downloading"})

    data = _service({"device_id": "device-1"}, provider).get(
        bot_id="bot-1", owner_id="owner-1", header_space_id=None
    )

    assert data == {"progress": "35", "status": "downloading"}
    assert provider.calls == [
        {"bot_uuid": "device-1", "tenant": "", "device_affinity": "owner-1"}
    ]


@pytest.mark.parametrize(
    "error",
    [BaasNoDevicesFoundError("no devices"), BaasNoActiveDevicesError(status_code=404)],
)
def test_no_device_errors_return_waiting_device(error: Exception):
    data = _service({"device_id": "device-1"}, _Provider(error=error)).get(
        bot_id="bot-1", owner_id="owner-1", header_space_id=None
    )

    assert data == {
        "progress": "0",
        "state": WAITING_DEVICE_STATE,
        "message": WAITING_DEVICE_MESSAGE,
    }


def test_transient_upstream_error_returns_waiting_daemon():
    data = _service(
        {"device_id": "device-1"},
        _Provider(error=BaasTransientServiceError("daemon offline")),
    ).get(bot_id="bot-1", owner_id="owner-1", header_space_id=None)

    assert data == {
        "progress": "0",
        "state": WAITING_DAEMON_STATE,
        "message": WAITING_DAEMON_MESSAGE,
    }


@pytest.mark.parametrize(
    "error",
    [BaasBotNotFoundError("bot released"), BaasServiceError("internal error")],
)
def test_terminal_upstream_errors_still_raise(error: Exception):
    with pytest.raises(BotInventoryUpstreamError):
        _service({"device_id": "device-1"}, _Provider(error=error)).get(
            bot_id="bot-1", owner_id="owner-1", header_space_id=None
        )
