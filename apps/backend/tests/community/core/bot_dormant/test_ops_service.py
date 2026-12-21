from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_dormant.ops_service import DormantOpsService
from agentclaw.community.core.bot_dormant.recycle_service import RecycleBotService
from agentclaw.community.core.bot_dormant.service import DormantBotService
from agentclaw.community.plugin_api.passport import PassportPlugin


def test_unfreeze_passport_one_only_calls_passport() -> None:
    dormant_service = MagicMock(spec=DormantBotService)
    passport = MagicMock(spec=PassportPlugin)
    service = DormantOpsService(
        dormant_service, passport, MagicMock(spec=RecycleBotService)
    )

    result = service.unfreeze_passport_one(
        bot_id="default",
        owner_id="37565",
        reason="recover license",
    )

    assert result == {
        "bot_id": "default",
        "owner_id": "37565",
        "status": "passport_online",
    }
    passport.unfreeze_agent_passport.assert_called_once_with(
        bot_id="default",
        owner_workno="37565",
        reason="recover license",
    )
    assert dormant_service.mock_calls == []


def test_unfreeze_passport_one_propagates_passport_error() -> None:
    passport = MagicMock(spec=PassportPlugin)
    passport.unfreeze_agent_passport.side_effect = RuntimeError(
        "passport unavailable"
    )
    service = DormantOpsService(
        MagicMock(spec=DormantBotService),
        passport,
        MagicMock(spec=RecycleBotService),
    )

    with pytest.raises(RuntimeError, match="passport unavailable"):
        service.unfreeze_passport_one(
            bot_id="default",
            owner_id="37565",
            reason="recover license",
        )


def test_real_recycle_submits_shared_task_without_early_success():
    dormant = MagicMock(spec=DormantBotService)
    recycle = MagicMock(spec=RecycleBotService)
    recycle.submit.return_value = {"bot_id": "b1", "owner_id": "u1", "status": "ACTIVE",
                                   "changed": True, "operation_id": "op-1", "phase": "QUEUED"}
    service = DormantOpsService(dormant, MagicMock(spec=PassportPlugin), recycle)
    result = service.recycle_one(bot_id="b1", owner_id="u1", dry_run=False, reason="manual test")
    assert result["run_id"] == result["operation_id"] == "op-1"
    assert result["phase"] == "QUEUED" and result["status"] == "ACTIVE"
    assert result["dry_run"] is False
    kwargs = recycle.submit.call_args.kwargs
    assert kwargs["source"] == "manual_ops" and kwargs["reason"] == "manual test"
    recycle.recycle.assert_not_called()
    dormant.record_manual_recycle.assert_not_called()
    dormant.record_manual_recycle_error.assert_not_called()


def test_recycle_default_preserves_preview_without_submitting_task():
    dormant = MagicMock(spec=DormantBotService)
    recycle = MagicMock(spec=RecycleBotService)
    service = DormantOpsService(dormant, MagicMock(spec=PassportPlugin), recycle)
    result = service.recycle_one(bot_id="b1", owner_id="u1")
    assert result["dry_run"] is True and result["status"] == "dry_run_recycled"
    assert result["run_id"].startswith("manual-recycle-")
    recycle.submit.assert_not_called()
    recycle.recycle.assert_not_called()
    dormant.record_manual_recycle.assert_called_once()
    call_kwargs = dormant.record_manual_recycle.call_args.kwargs
    assert call_kwargs["bot_id"] == "b1"
    assert call_kwargs["owner_id"] == "u1"
    assert call_kwargs["dry_run"] is True
    assert call_kwargs["validate_dry_run"] is recycle.ensure_supported
