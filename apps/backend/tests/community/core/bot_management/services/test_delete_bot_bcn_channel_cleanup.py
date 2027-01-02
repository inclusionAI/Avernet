"""End-to-end Backend unit tests for cleaning BCN channel bindings on bot deletion."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from agentclaw.community.core.bot_management.bcn_identity import (
    bcn_channel_binding_targets,
    channel_cleanup_identity_ids,
)
from agentclaw.community.core.bot_management.services.bcn_service import (
    BcnServiceError,
)
from agentclaw.community.core.bot_management.services.cleanup_service import (
    BotCleanupService,
)
from agentclaw.community.core.repository.implementations.chat.channel import (
    ChannelRepository,
)
from tests.community.core.bot_management.services.test_bcn_service_register_provider import (
    _ok_response,
    http as bcn_http_fixture,
    service as bcn_service_fixture,
)
from tests.community.core.bot_management.services.test_bot_service_misc import (
    _make_bot,
    _make_service,
)
from tests.community.core.desktop_bot.services.test_desktop_bot_service import (
    _make_service_with_mocks as _make_desktop_service_with_mocks,
)
from tests.community.repository.chat.test_channel_unified import _make_db

# Re-expose pytest fixtures imported from sibling test modules.
service = bcn_service_fixture
http = bcn_http_fixture


class TestBcnChannelBindingTargetsHelper:
    def test_collects_additional_composite_targets_excluding_primary_and_default(self):
        personal_bot = {
            "bot_id": "bot_1",
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "personal",
        }
        assert bcn_channel_binding_targets(
            personal_bot, "u001", "bot_1:staff_u001"
        ) == ["bot_1:u001"]

        desktop_bot = {
            "bot_id": "desk_1",
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
        }
        assert bcn_channel_binding_targets(
            desktop_bot, "u001", "desk_1:u001"
        ) == ["desk_1:staff_u001"]

        converted_service_bot = {
            "bot_id": "svc_1",
            "owner_id": "new_owner",
            "entity_id": "staff_person",
            "bot_type": "service",
            "ext": {"bcn_provider_bot_ref": "svc_1:person"},
        }
        assert bcn_channel_binding_targets(
            converted_service_bot, "new_owner", "svc_1:person"
        ) == ["svc_1:staff_person", "svc_1:new_owner"]

        default_bot = {
            "bot_id": "default",
            "owner_id": "u001",
            "entity_id": "staff_u001",
        }
        assert bcn_channel_binding_targets(default_bot, "u001", "default:u001") == []

    def test_channel_cleanup_identity_ids_deduplicates_and_excludes_shared_default(self):
        bot = {
            "bot_id": "svc_1",
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "ext": {"bcn_provider_bot_ref": "svc_1:old_personal_owner"},
        }
        assert channel_cleanup_identity_ids(
            bot, "u001", ("aideskdingding", "staff_u001", "")
        ) == ["staff_u001", "u001", "old_personal_owner"]

        # Mismatched bot_id or shared template suffix in stored ref must be ignored.
        mismatched = {
            "bot_id": "svc_1",
            "owner_id": "u001",
            "ext": {"bcn_provider_bot_ref": "other_bot:foreign_owner"},
        }
        assert channel_cleanup_identity_ids(mismatched, "u001") == ["u001"]

        shared_ref = {
            "bot_id": "svc_1",
            "owner_id": "u001",
            "ext": {"bcn_provider_bot_ref": "svc_1:aideskdingding"},
        }
        assert channel_cleanup_identity_ids(shared_ref, "u001") == ["u001"]


class TestBcnServiceChannelBindingsCleanup:
    @patch(
        "agentclaw.community.core.bot_management.services.bcn_service.get_current_env",
        return_value="dev",
    )
    def test_dev_env_skipped_no_http_call(self, _mock_env, service, http):
        result = service.delete_provider_bot_channel_bindings(
            teamclaw_bot_uuid="bot_001",
            owner_workno="u001",
        )
        assert result["skipped"] is True
        assert result["deleted_count"] == 0
        assert http.calls_to("delete") == []

    @patch(
        "agentclaw.community.core.bot_management.services.bcn_service.get_current_env",
        return_value="pre",
    )
    def test_pre_env_deletes_channel_bindings_via_provider_route(
        self, _mock_env, service, http
    ):
        http.set_response("delete", _ok_response(200, {"deleted_count": 2}))

        result = service.delete_provider_bot_channel_bindings(
            teamclaw_bot_uuid="bot_001",
            owner_workno="u001",
            provider_bot_ref="bot_001:staff_u001",
        )

        assert result == {
            "deleted_count": 2,
            "provider_id": "prv_40354c8a",
            "provider_bot_ref": "bot_001:staff_u001",
        }
        call = http.calls_to("delete")[0]
        assert (
            call.args[0]
            == "/providers/prv_40354c8a/bots/bot_001:staff_u001/channel-bindings"
        )
        assert call.kwargs["headers"]["Authorization"] == "Bearer test-bcn-token"

    @patch(
        "agentclaw.community.core.bot_management.services.bcn_service.get_current_env",
        return_value="pre",
    )
    def test_404_degrades_gracefully_for_older_bcs(self, _mock_env, service, http):
        http.set_response("delete", _ok_response(404))

        result = service.delete_provider_bot_channel_bindings(
            teamclaw_bot_uuid="bot_001",
            owner_workno="u001",
            provider_bot_ref="bot_001:staff_u001",
        )

        assert result["unsupported"] is True
        assert result["deleted_count"] == 0

    @patch(
        "agentclaw.community.core.bot_management.services.bcn_service.get_current_env",
        return_value="pre",
    )
    def test_500_raises_bcn_service_error(self, _mock_env, service, http):
        http.set_response("delete", _ok_response(500))

        with pytest.raises(BcnServiceError):
            service.delete_provider_bot_channel_bindings(
                teamclaw_bot_uuid="bot_001",
                owner_workno="u001",
            )

    @pytest.mark.parametrize(
        ("bot_uuid", "owner_workno", "provider_bot_ref"),
        [
            ("bot_001", "u001", "other_bot:u001"),
            ("bot_001", "u001", "bot_001:"),
            ("bot_001", "u001", "bot_001:   "),
            ("bot_001", "u001", "bot_001:u001/../../other"),
            ("bot_001", "u001", "bot_001:u001?x=1"),
            ("bot_001", "u001", "bot_001:u001#frag"),
            ("bot_001", "u001", "bot_001:u001 space"),
            ("bot_001", "u001", "bot_001:u001;admin=1"),
            ("bot_001", "u001", "bot_001:" + "a" * 260),
            ("bot_001", "u001", "bot_001:u001@host"),
            ("", "u001", None),
            ("bot_001", "", None),
            ("bot_001", "u001/../x", None),
            ("bot_001", "u001;x=1", None),
        ],
    )
    def test_rejects_invalid_or_unsafe_provider_bot_ref(
        self, service, http, bot_uuid, owner_workno, provider_bot_ref
    ):
        with pytest.raises(BcnServiceError, match="Invalid provider_bot_ref"):
            service.delete_provider_bot_channel_bindings(
                teamclaw_bot_uuid=bot_uuid,
                owner_workno=owner_workno,
                provider_bot_ref=provider_bot_ref,
            )
        with pytest.raises(BcnServiceError, match="Invalid provider_bot_ref"):
            service.delete_provider_bot(
                teamclaw_bot_uuid=bot_uuid,
                owner_workno=owner_workno,
                provider_bot_ref=provider_bot_ref,
            )
        assert http.calls_to("delete") == []

    @patch(
        "agentclaw.community.core.bot_management.services.bcn_service.get_current_env",
        return_value="pre",
    )
    def test_delete_provider_bot_reflects_deleted_false_payload(
        self, _mock_env, service, http
    ):
        http.set_response(
            "delete",
            _ok_response(200, {"deleted": False, "message": "bot is not registered in BCS"}),
        )

        result = service.delete_provider_bot(
            teamclaw_bot_uuid="bot_001",
            owner_workno="u001",
        )
        assert result["deleted"] is False


class TestBotServiceDeleteBcnChannelCleanup:
    def test_delete_bot_cleans_local_single_and_multi_channels_and_preserves_other_bots(
        self, tmp_path
    ):
        db = _make_db(tmp_path)
        channel_repo = ChannelRepository(db)
        cleanup_service = BotCleanupService(
            skill_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            skill_set_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            desired_state_repo=MagicMock(
                purge_bot_installations=MagicMock(return_value={"skills": 0, "mcps": 0})
            ),
            startup_script_purge=MagicMock(delete=MagicMock(return_value=False)),
            channel_repo=channel_repo,
        )

        ch1 = channel_repo.insert_channel(
            type="dingding",
            description="bcn-1",
            identity_id="staff_user001",
            bind_bot_id="bot001",
            config={"binding_mode": "bcn_gateway", "robot_code": "r1"},
            status="1",
            stage="draft",
        )
        ch2 = channel_repo.insert_channel(
            type="dingding",
            description="bcn-2",
            identity_id="user001",
            bind_bot_id="bot001",
            config={"binding_mode": "bcn_gateway", "robot_code": "r2"},
            status="1",
            stage=None,
        )
        ch_other_bot = channel_repo.insert_channel(
            type="dingding",
            description="other-bot",
            identity_id="staff_user001",
            bind_bot_id="bot002",
            config={"binding_mode": "bcn_gateway", "robot_code": "r3"},
            status="1",
        )

        svc = _make_service()
        svc._cleanup_service = cleanup_service
        bot = _make_bot(
            bot_id="bot001",
            binding_id=None,
            owner_id="user001",
            entity_id="staff_user001",
        )
        svc._repository.get_by_id_and_owner.return_value = bot
        svc._passport_plugin.destroy_passport.return_value = None
        svc._repository.soft_delete_by_owner.return_value = True
        svc._bcn_service.delete_provider_bot.return_value = {"deleted": True}
        svc._bcn_service.delete_provider_bot_channel_bindings.return_value = {
            "deleted_count": 1
        }

        assert svc.delete_bot("bot001", "user001") is True

        # Both local channel rows (entity_id + owner_id) soft-deleted; other bot untouched.
        assert channel_repo.get_by_id(ch1).deleted == 1
        assert channel_repo.get_by_id(ch2).deleted == 1
        assert channel_repo.get_by_id(ch_other_bot).deleted == 0

        # BCN provider delete called for primary ref, plus channel-bindings sweep for owner ref.
        svc._bcn_service.delete_provider_bot.assert_called_once_with(
            teamclaw_bot_uuid="bot001",
            owner_workno="user001",
            provider_bot_ref="bot001:staff_user001",
        )
        svc._bcn_service.delete_provider_bot_channel_bindings.assert_called_once_with(
            teamclaw_bot_uuid="bot001",
            owner_workno="user001",
            provider_bot_ref="bot001:user001",
        )

    def test_delete_bot_without_channels_succeeds_cleanly(self, tmp_path):
        db = _make_db(tmp_path)
        channel_repo = ChannelRepository(db)
        cleanup_service = BotCleanupService(
            skill_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            skill_set_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            desired_state_repo=MagicMock(
                purge_bot_installations=MagicMock(return_value={"skills": 0, "mcps": 0})
            ),
            startup_script_purge=MagicMock(delete=MagicMock(return_value=False)),
            channel_repo=channel_repo,
        )
        svc = _make_service()
        svc._cleanup_service = cleanup_service
        bot = _make_bot(
            bot_id="bot_empty",
            binding_id=None,
            owner_id="user001",
            entity_id="staff_user001",
        )
        svc._repository.get_by_id_and_owner.return_value = bot
        svc._passport_plugin.destroy_passport.return_value = None
        svc._repository.soft_delete_by_owner.return_value = True
        svc._bcn_service.delete_provider_bot.return_value = {
            "deleted": False,
            "skipped": True,
        }

        assert svc.delete_bot("bot_empty", "user001") is True
        # When skipped (no provider_admin_token), no extra channel-bindings calls are issued.
        svc._bcn_service.delete_provider_bot_channel_bindings.assert_not_called()

    def test_delete_bot_falls_back_to_channel_bindings_cleanup_when_provider_delete_fails(
        self,
    ):
        svc = _make_service()
        bot = _make_bot(
            bot_id="bot001",
            binding_id=None,
            owner_id="user001",
            entity_id="staff_user001",
        )
        svc._repository.get_by_id_and_owner.return_value = bot
        svc._passport_plugin.destroy_passport.return_value = None
        svc._repository.soft_delete_by_owner.return_value = True
        svc._bcn_service.delete_provider_bot.side_effect = BcnServiceError(
            "409 bot_in_organization"
        )
        svc._bcn_service.delete_provider_bot_channel_bindings.return_value = {
            "deleted_count": 2
        }

        assert svc.delete_bot("bot001", "user001") is True
        called_refs = [
            call.kwargs["provider_bot_ref"]
            for call in svc._bcn_service.delete_provider_bot_channel_bindings.call_args_list
        ]
        assert called_refs == ["bot001:staff_user001", "bot001:user001"]

    def test_delete_handed_off_service_bot_cleans_original_owner_channel_rows(
        self, tmp_path
    ):
        db = _make_db(tmp_path)
        channel_repo = ChannelRepository(db)
        cleanup_service = BotCleanupService(
            skill_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            skill_set_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            desired_state_repo=MagicMock(
                purge_bot_installations=MagicMock(return_value={"skills": 0, "mcps": 0})
            ),
            startup_script_purge=MagicMock(delete=MagicMock(return_value=False)),
            channel_repo=channel_repo,
        )
        ch_old_owner = channel_repo.insert_channel(
            type="dingding",
            description="personal-stage-bcn",
            identity_id="staff_original_owner",
            bind_bot_id="svc_handoff_1",
            config={"binding_mode": "bcn_gateway", "robot_code": "r_old"},
            status="1",
            stage="draft",
        )
        ch_new_owner = channel_repo.insert_channel(
            type="dingding",
            description="service-stage-bcn",
            identity_id="svc_entity_1",
            bind_bot_id="svc_handoff_1",
            config={"binding_mode": "bcn_gateway", "robot_code": "r_new"},
            status="1",
            stage="online",
        )
        ch_shared = channel_repo.insert_channel(
            type="dingding",
            description="shared-template",
            identity_id="aideskdingding",
            bind_bot_id="svc_handoff_1",
            config={"binding_mode": "bcn_gateway"},
            status="1",
        )

        svc = _make_service()
        svc._cleanup_service = cleanup_service
        bot = _make_bot(
            bot_id="svc_handoff_1",
            binding_id=None,
            owner_id="new_owner_002",
            entity_id="svc_entity_1",
            bot_type="service",
            ext={"bcn_provider_bot_ref": "svc_handoff_1:staff_original_owner"},
        )
        svc._repository.get_by_id_and_owner.return_value = bot
        svc._passport_plugin.destroy_passport.return_value = None
        svc._repository.soft_delete_by_owner.return_value = True
        svc._bcn_service.delete_provider_bot.return_value = {"deleted": True}
        svc._bcn_service.delete_provider_bot_channel_bindings.return_value = {
            "deleted_count": 0
        }

        assert svc.delete_bot("svc_handoff_1", "new_owner_002") is True
        assert channel_repo.get_by_id(ch_old_owner).deleted == 1
        assert channel_repo.get_by_id(ch_new_owner).deleted == 1
        assert channel_repo.get_by_id(ch_shared).deleted == 0

    def test_default_bot_skips_bcn_and_local_channel_cleanup(self):
        svc = _make_service()
        bot = _make_bot(
            bot_id="default",
            binding_id=None,
            owner_id="user001",
            entity_id="staff_user001",
        )
        svc._repository.get_by_id_and_owner.return_value = bot
        svc._passport_plugin.destroy_passport.return_value = None
        svc._repository.soft_delete_by_owner.return_value = True

        assert svc.delete_bot("default", "user001") is True
        svc._bcn_service.delete_provider_bot.assert_not_called()
        svc._bcn_service.delete_provider_bot_channel_bindings.assert_not_called()
        svc._cleanup_service.cleanup_single_bot_data.assert_not_called()
        svc._cleanup_service.cleanup_bot_channels.assert_not_called()


class TestDesktopBotDeleteBcnAndChannelCleanup:
    def test_desktop_delete_syncs_bcn_and_cleans_local_channels(self):
        service, mocks = _make_desktop_service_with_mocks()
        binding = MagicMock(
            id=1,
            bot_id="desktop_bot_001",
            device_id="m-001",
            entity_id="staff_u001",
            entity_type="staff",
            status="ACTIVE",
            device_props={},
        )
        bot = {
            "bot_id": "desktop_bot_001",
            "device_id": "m-001",
            "binding_id": 1,
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
            "env": "pre",
            "ext": {},
        }
        mocks["bot_repo"].get_by_id_and_owner.return_value = bot
        mocks["bot_repo"].soft_delete_by_owner.return_value = True
        mocks["binding_repo"].get_by_id.return_value = binding
        mocks["baas"].destroy_bot.return_value = {"publish_id": 5}
        mocks["baas"].approve_publish.return_value = {"status": "SUCCESS"}

        result = service.delete(bot_id="desktop_bot_001", user_id="u001")

        assert result["status"] == "DELETED"
        mocks["bot_service"]._sync_provider_bot_delete_to_bcn.assert_called_once()
        sync_call = mocks["bot_service"]._sync_provider_bot_delete_to_bcn.call_args
        assert sync_call.args == ("desktop_bot_001", "u001")
        assert sync_call.kwargs["bot"]["entity_id"] == "staff_u001"
        assert sync_call.kwargs["bot"]["owner_id"] == "u001"

        mocks["bot_service"]._cleanup_bot_associated_data.assert_called_once_with(
            "desktop_bot_001",
            "staff_u001",
            channel_identity_ids=["staff_u001", "u001"],
        )

    def test_desktop_delete_bcn_failure_still_cleans_local_channels_and_returns_deleted(
        self,
    ):
        service, mocks = _make_desktop_service_with_mocks()
        binding = MagicMock(
            id=1,
            bot_id="desktop_bot_001",
            device_id="m-001",
            entity_id="staff_u001",
            entity_type="staff",
            status="ACTIVE",
            device_props={},
        )
        bot = {
            "bot_id": "desktop_bot_001",
            "device_id": "m-001",
            "binding_id": 1,
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
            "env": "pre",
            "ext": {},
        }
        mocks["bot_repo"].get_by_id_and_owner.return_value = bot
        mocks["bot_repo"].soft_delete_by_owner.return_value = True
        mocks["binding_repo"].get_by_id.return_value = binding
        mocks["baas"].destroy_bot.return_value = {}
        mocks["bot_service"]._sync_provider_bot_delete_to_bcn.side_effect = (
            RuntimeError("bcn unavailable")
        )

        result = service.delete(bot_id="desktop_bot_001", user_id="u001")

        assert result["status"] == "DELETED"
        mocks["bot_service"]._cleanup_bot_associated_data.assert_called_once()

    def test_desktop_delete_skips_bcn_and_associated_cleanup_when_release_binding_raises(
        self,
    ):
        service, mocks = _make_desktop_service_with_mocks()
        binding = MagicMock(
            id=1,
            bot_id="desktop_bot_001",
            device_id="m-001",
            entity_id="staff_u001",
            entity_type="staff",
            status="ACTIVE",
            device_props={},
        )
        bot = {
            "bot_id": "desktop_bot_001",
            "device_id": "m-001",
            "binding_id": 1,
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
            "env": "pre",
            "ext": {},
        }
        mocks["bot_repo"].get_by_id_and_owner.return_value = bot
        mocks["binding_repo"].get_by_id.return_value = binding
        mocks["binding_repo"].release_binding.side_effect = RuntimeError("DB down")
        mocks["baas"].destroy_bot.return_value = {}

        result = service.delete(bot_id="desktop_bot_001", user_id="u001")

        assert result["status"] == "DELETED"
        mocks["bot_repo"].soft_delete_by_owner.assert_not_called()
        mocks["bot_service"]._sync_provider_bot_delete_to_bcn.assert_not_called()
        mocks["bot_service"]._cleanup_bot_associated_data.assert_not_called()

    def test_desktop_delete_skips_bcn_and_associated_cleanup_when_soft_delete_not_confirmed(
        self,
    ):
        service, mocks = _make_desktop_service_with_mocks()
        binding = MagicMock(
            id=1,
            bot_id="desktop_bot_001",
            device_id="m-001",
            entity_id="staff_u001",
            entity_type="staff",
            status="ACTIVE",
            device_props={},
        )
        bot = {
            "bot_id": "desktop_bot_001",
            "device_id": "m-001",
            "binding_id": 1,
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
            "env": "pre",
            "ext": {},
        }
        mocks["bot_repo"].get_by_id_and_owner.return_value = bot
        mocks["bot_repo"].soft_delete_by_owner.return_value = False
        mocks["binding_repo"].get_by_id.return_value = binding
        mocks["baas"].destroy_bot.return_value = {}

        result = service.delete(bot_id="desktop_bot_001", user_id="u001")

        assert result["status"] == "DELETED"
        mocks["bot_repo"].soft_delete_by_owner.assert_called_once_with(
            bot_id="desktop_bot_001",
            owner_id="staff_u001",
        )
        mocks["bot_service"]._sync_provider_bot_delete_to_bcn.assert_not_called()
        mocks["bot_service"]._cleanup_bot_associated_data.assert_not_called()

    def test_desktop_delete_cleans_real_channel_repository_rows_and_preserves_other_bots(
        self, tmp_path
    ):
        db = _make_db(tmp_path)
        channel_repo = ChannelRepository(db)
        cleanup_service = BotCleanupService(
            skill_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            skill_set_repo=MagicMock(delete_by_bot_id=MagicMock(return_value=0)),
            desired_state_repo=MagicMock(
                purge_bot_installations=MagicMock(return_value={"skills": 0, "mcps": 0})
            ),
            startup_script_purge=MagicMock(delete=MagicMock(return_value=False)),
            channel_repo=channel_repo,
        )
        ch_entity = channel_repo.insert_channel(
            type="dingding",
            description="desktop-entity-bcn",
            identity_id="staff_u001",
            bind_bot_id="desktop_bot_real",
            config={"binding_mode": "bcn_gateway", "robot_code": "r_desk_1"},
            status="1",
            stage="draft",
        )
        ch_owner = channel_repo.insert_channel(
            type="dingding",
            description="desktop-owner-bcn",
            identity_id="u001",
            bind_bot_id="desktop_bot_real",
            config={"binding_mode": "bcn_gateway", "robot_code": "r_desk_2"},
            status="1",
            stage=None,
        )
        ch_other_bot = channel_repo.insert_channel(
            type="dingding",
            description="other-desktop-bot",
            identity_id="staff_u001",
            bind_bot_id="desktop_bot_other",
            config={"binding_mode": "bcn_gateway", "robot_code": "r_other"},
            status="1",
        )
        ch_shared = channel_repo.insert_channel(
            type="dingding",
            description="shared-default",
            identity_id="aideskdingding",
            bind_bot_id="desktop_bot_real",
            config={"binding_mode": "bcn_gateway"},
            status="1",
        )

        real_bot_service = _make_service()
        real_bot_service._cleanup_service = cleanup_service
        real_bot_service._bcn_service.delete_provider_bot.return_value = {"deleted": True}
        real_bot_service._bcn_service.delete_provider_bot_channel_bindings.return_value = {
            "deleted_count": 1
        }

        desktop_service, mocks = _make_desktop_service_with_mocks()
        desktop_service._bot_service_provider = lambda: real_bot_service

        binding = MagicMock(
            id=7,
            bot_id="desktop_bot_real",
            device_id="m-007",
            entity_id="staff_u001",
            entity_type="staff",
            status="ACTIVE",
            device_props={},
        )
        bot = {
            "bot_id": "desktop_bot_real",
            "device_id": "m-007",
            "binding_id": 7,
            "owner_id": "u001",
            "entity_id": "staff_u001",
            "bot_type": "desktop",
            "env": "pre",
            "ext": {},
        }
        mocks["bot_repo"].get_by_id_and_owner.return_value = bot
        mocks["bot_repo"].soft_delete_by_owner.return_value = True
        mocks["binding_repo"].get_by_id.return_value = binding
        mocks["baas"].destroy_bot.return_value = {}

        result = desktop_service.delete(bot_id="desktop_bot_real", user_id="u001")

        assert result["status"] == "DELETED"
        assert channel_repo.get_by_id(ch_entity).deleted == 1
        assert channel_repo.get_by_id(ch_owner).deleted == 1
        assert channel_repo.get_by_id(ch_other_bot).deleted == 0
        assert channel_repo.get_by_id(ch_shared).deleted == 0
        real_bot_service._bcn_service.delete_provider_bot.assert_called_once_with(
            teamclaw_bot_uuid="desktop_bot_real",
            owner_workno="u001",
        )
        real_bot_service._bcn_service.delete_provider_bot_channel_bindings.assert_called_once_with(
            teamclaw_bot_uuid="desktop_bot_real",
            owner_workno="u001",
            provider_bot_ref="desktop_bot_real:staff_u001",
        )
