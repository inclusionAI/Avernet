"""Passport lifecycle filtering and observer contracts."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.devices.errors import DeviceServiceError
from agentclaw.community.core.bot_management.services.bot_service import BotServiceError
from agentclaw.community.core.devices.models import DeviceBindingStatus
from agentclaw.community.core.service_bot.repository.models import PublishStatus
from tests.community.services.test_bot_passport import (
    TestBotServicePassportIntegration as PassportFixtures,
)

class TestPassportDeviceUpdateObserver(PassportFixtures):
    @pytest.fixture
    def passport_observer(self):
        return MagicMock()

    @pytest.mark.parametrize("role", ["personal", "draft"])
    def test_observes_concrete_failed_device_without_changing_error(
        self, bot_service, mock_bot_repository, passport_observer, role,
    ):
        from agentclaw.community.core.devices.errors import DeviceHeaderUpdateFailure

        bot_type = "personal" if role == "personal" else "service"
        mock_bot_repository.get_by_id_and_owner.return_value = {
            "bot_type": bot_type,
            "owner_id": "owner",
            "entity_id": "resource-owner",
            "avernet_tenant": "tenant-a",
            "binding_id": 42,
            "status": "ACTIVE",
        }
        update = MagicMock()
        update.get_device.return_value = SimpleNamespace(
            status="ACTIVE", device_id="logical-id",
            device_provider="arca",
            device_props={"sandbox_id": "sandbox@1", "callback_token": "private"},
        )
        update.update_device_headers.side_effect = DeviceHeaderUpdateFailure(
            "upstream error text", sandbox_id="sandbox@1",
        )
        bot_service._device_service_provider = lambda: update
        bot_service._bot_publish_repo.get_by_publish_bot_id.return_value = None
        bot_service._device_binding_repo.list_active_caller_instance_bindings.return_value = []
        passport_observer.side_effect = RuntimeError("queue unavailable")

        with pytest.raises(BotServiceError, match="upstream error text"):
            bot_service.hot_update_passport_token_to_device("bot-1", "owner", "token")
        event = passport_observer.call_args.args[0]
        assert event.bot_id == "bot-1"
        assert event.owner_id == "owner"
        assert event.tenant_id == "tenant-a"
        assert event.role == role
        assert event.binding_id == 42
        assert event.sandbox_id == "sandbox@1"
        assert event.failure_reason == "device_update_failed"
        assert event.device.device_props == {"sandbox_id": "sandbox@1"}


    def test_observes_an_acknowledged_apply_and_ignores_preflight_failures(
        self, bot_service, mock_bot_repository, passport_observer,
    ):
        mock_bot_repository.get_by_id_and_owner.return_value = {
            "bot_type": "personal",
            "owner_id": "owner",
            "avernet_tenant": "tenant-a",
            "binding_id": 42,
            "status": "ACTIVE",
        }
        update = MagicMock()
        update.get_device.return_value = SimpleNamespace(
            status="ACTIVE", device_id="logical-id", device_provider="arca",
            device_props={"sandbox_id": "sandbox@1"},
        )
        update.update_device_headers.return_value = True
        bot_service._device_service_provider = lambda: update

        result = bot_service.hot_update_passport_token_to_device("bot-1", "owner", "token")

        assert result["bindings"][0]["device_count"] == 1
        event = passport_observer.call_args.args[0]
        assert event.sandbox_id == "sandbox@1"
        assert event.failure_reason is None
        passport_observer.reset_mock()
        update.update_device_headers.side_effect = DeviceServiceError("could not build rule")
        with pytest.raises(BotServiceError, match="could not build rule"):
            bot_service.hot_update_passport_token_to_device("bot-1", "owner", "token")
        passport_observer.assert_not_called()


INACTIVE_STATUSES = [
    status for status in DeviceBindingStatus
    if status not in {DeviceBindingStatus.ACTIVE, DeviceBindingStatus.PENDING}
]


def binding(binding_id, status, provider="baas"):
    return SimpleNamespace(
        id=binding_id, status=status, device_id=f"device-{binding_id}",
        device_provider=provider, device_props={"sandbox_id": f"sandbox-{binding_id}"},
    )


class TestPassportLifecycle(PassportFixtures):
    @pytest.fixture
    def passport_observer(self):
        return MagicMock()

    @pytest.fixture
    def runtime(self, bot_service, mock_bot_repository):
        bot = {
            "bot_type": "personal", "status": "ACTIVE", "binding_id": 20,
            "owner_id": "owner", "entity_id": "owner", "avernet_tenant": "tenant",
            "ext": {"passport": {"agent_code": "agent"}},
        }
        mock_bot_repository.get_by_id_and_owner.return_value = bot
        service = MagicMock()
        service.get_device.return_value = binding(20, "ACTIVE", "arca")
        service.update_device_headers.return_value = True
        bot_service._device_service_provider = lambda: service
        publish = MagicMock()
        bot_service._bot_publish_provider = lambda: publish
        bot_service._bot_publish_repo.get_by_publish_bot_id.return_value = None
        bot_service._device_binding_repo.list_active_caller_instance_bindings.return_value = []
        return bot, service, publish

    @pytest.mark.parametrize("status", INACTIVE_STATUSES + ["UNKNOWN", None])
    def test_personal_bot_inactive_skips_without_device_lookup(
        self, bot_service, runtime, passport_observer, status, caplog,
    ):
        bot, service, _ = runtime
        bot["status"] = status
        result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        assert result["skipped"] is True
        assert result["bindings"] == []
        assert result["reason"] == "inactive bot status"
        service.get_device.assert_not_called()
        service.update_device_headers.assert_not_called()
        passport_observer.assert_not_called()
        assert not [record for record in caplog.records if record.levelno >= 40]

    @pytest.mark.parametrize("status", INACTIVE_STATUSES)
    def test_personal_inactive_binding_skips_without_observation(
        self, bot_service, runtime, passport_observer, status, caplog,
    ):
        _, service, _ = runtime
        service.get_device.return_value.status = status
        result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        assert result["skipped"] is True
        assert result["bindings"] == []
        assert result["reason"] == "inactive binding status"
        service.update_device_headers.assert_not_called()
        passport_observer.assert_not_called()
        assert not [record for record in caplog.records if record.levelno >= 40]

    @staticmethod
    def publish_targets(bot_service, publish, online, verify):
        records = {
            PublishStatus.SUCCESS.value: SimpleNamespace(id=1, ext={"binding": {"online": 21}}),
            PublishStatus.VALIDATING.value: SimpleNamespace(id=2, ext={"binding": {"verify": 22}}),
        }
        bot_service._bot_publish_repo.get_by_publish_bot_id.side_effect = (
            lambda **kwargs: records[kwargs["publish_status"]]
        )
        publish.get_device_binding_by_id.side_effect = {21: online, 22: verify}.get

    @pytest.mark.parametrize("draft_status", ["FAILED", "STOPPED"])
    def test_inactive_draft_does_not_suppress_other_runtime_targets(
        self, bot_service, runtime, passport_observer, draft_status,
    ):
        bot, service, publish = runtime
        bot.update(bot_type="service", status=draft_status)
        self.publish_targets(bot_service, publish, binding(21, "ACTIVE"), binding(22, "PENDING"))
        bot_service._device_binding_repo.list_active_caller_instance_bindings.return_value = [
            binding(30, "ACTIVE"), binding(31, "FAILED"),
        ]
        service.update_device_headers.return_value = [{"device_uuid": "physical"}]
        result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        assert {item["type"] for item in result["bindings"]} == {"online", "verify", "caller"}
        assert "skipped" not in result
        service.get_device.assert_not_called()
        assert service.update_device_headers.call_count == 3
        passport_observer.assert_not_called()

    @pytest.mark.parametrize("draft_inactive", ["bot", "binding"])
    def test_service_all_runtime_targets_inactive_returns_skipped(
        self, bot_service, runtime, passport_observer, draft_inactive, caplog,
    ):
        bot, service, publish = runtime
        bot["bot_type"] = "service"
        if draft_inactive == "bot":
            bot["status"] = "FAILED"
        else:
            service.get_device.return_value.status = "STOPPED"
        self.publish_targets(bot_service, publish, binding(21, "RELEASED"), binding(22, "OFFLINE"))
        bot_service._device_binding_repo.list_active_caller_instance_bindings.return_value = [
            binding(30, "RELEASING"),
        ]
        result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        assert result == {
            "token_prefix": "token", "bindings": [], "skipped": True,
            "reason": "all runtime targets are inactive",
        }
        service.update_device_headers.assert_not_called()
        passport_observer.assert_not_called()
        assert not [record for record in caplog.records if record.levelno >= 40]

    @pytest.mark.parametrize("bot_type", ["personal", "service"])
    @pytest.mark.parametrize("bot_status", ["ACTIVE", "PENDING"])
    @pytest.mark.parametrize("binding_status", ["ACTIVE", "PENDING"])
    @pytest.mark.parametrize("fails", [False, True])
    def test_running_target_preserves_receipts_and_observer(
        self, bot_service, runtime, passport_observer, bot_type, bot_status,
        binding_status, fails,
    ):
        from agentclaw.community.core.devices.errors import DeviceHeaderUpdateFailure

        bot, service, _ = runtime
        bot.update(bot_type=bot_type, status=bot_status)
        service.get_device.return_value.status = binding_status
        if fails:
            service.update_device_headers.side_effect = DeviceHeaderUpdateFailure(
                "runtime unavailable", sandbox_id="sandbox-20",
            )
            with pytest.raises(BotServiceError, match="runtime unavailable"):
                bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        else:
            result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
            assert "skipped" not in result
            assert result["bindings"][0]["device_count"] == 1
        service.update_device_headers.assert_called_once()
        passport_observer.assert_called_once()
        event = passport_observer.call_args.args[0]
        assert event.role == ("personal" if bot_type == "personal" else "draft")
        assert event.failure_reason == ("device_update_failed" if fails else None)

    @pytest.mark.parametrize("role", ["online", "verify", "caller"])
    @pytest.mark.parametrize("status", ["ACTIVE", "PENDING"])
    def test_running_service_target_failure_is_not_hidden_by_skips(
        self, bot_service, runtime, role, status,
    ):
        bot, service, publish = runtime
        bot.update(bot_type="service", status="FAILED")
        online = binding(21, status if role == "online" else "STOPPED")
        verify = binding(22, status if role == "verify" else "STOPPED")
        self.publish_targets(bot_service, publish, online, verify)
        if role == "caller":
            bot_service._device_binding_repo.list_active_caller_instance_bindings.return_value = [
                binding(30, status),
            ]
        service.update_device_headers.side_effect = DeviceServiceError("live update failed")
        with pytest.raises(BotServiceError, match="live update failed"):
            bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        service.update_device_headers.assert_called_once()

    def test_missing_runtime_bindings_preserve_existing_error(self, bot_service, runtime):
        bot, _, _ = runtime
        bot.update(bot_type="service", binding_id=None)
        with pytest.raises(BotServiceError, match="没有可用的设备 binding"):
            bot_service.hot_update_passport_token_to_device("bot", "owner", "token")

    @pytest.mark.parametrize("bot_type", ["personal", "service"])
    def test_lifecycle_filtering_without_recovery_observer(self, bot_service, runtime, bot_type):
        bot, service, _ = runtime
        bot.update(bot_type=bot_type, status="STOPPED")
        bot_service._passport_device_update_observer = None
        result = bot_service.hot_update_passport_token_to_device("bot", "owner", "token")
        assert result["skipped"] is True
        assert result["bindings"] == []
        service.update_device_headers.assert_not_called()
