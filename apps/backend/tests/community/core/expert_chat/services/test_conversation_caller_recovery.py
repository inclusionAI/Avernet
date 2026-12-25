from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.expert_chat.errors import BotNotFoundError
from agentclaw.community.core.expert_chat.services.expert_chat_caller_sessions import ExpertChatCallerSessionsMixin


def make_service(status="success", *, alive=False):
    service = ExpertChatCallerSessionsMixin()
    bot = {"bot_id": "bot", "owner_id": "owner", "status": "ACTIVE"}
    service._find_chat_bot = MagicMock(return_value=bot)
    service._online_chat_binding = MagicMock(return_value=1)
    service._is_independent_caller = MagicMock(return_value=True)
    service._instance_service = MagicMock()
    instance = {"status": status, "ext": {"bot_uuid": "runtime"}}
    service._instance_service.get_existing_caller_instance.return_value = instance
    service._instance_service.refresh_existing_caller_instance = AsyncMock(return_value=instance)
    service._instance_service.get_authorized_caller_connection = AsyncMock(return_value={"need_poll": True})
    service._instance_service.get_caller_instance_status = AsyncMock(return_value={"exists": True, "alive": alive})
    return service


ARGS = {"user_id": "human", "bot_id": "bot", "owner_id": "entity"}


@pytest.mark.asyncio
async def test_restart_targets_only_current_subject():
    service = make_service()
    assert not await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service.get_authorized_caller_connection.assert_awaited_once_with(
        operator_id="human", user_id="human", bot_id="bot", owner_id="owner",
        is_super_admin=False, force_upgrade=True,
    )


@pytest.mark.asyncio
async def test_poll_does_not_restart_or_allocate():
    service = make_service("init")
    assert not await service.recover_caller_instance(**ARGS, poll=True)
    service._instance_service.refresh_existing_caller_instance.assert_awaited_once_with("human", "bot", "owner")
    service._instance_service.get_authorized_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_healthy_instance_is_not_restarted_by_stale_click():
    service = make_service(alive=True)
    assert await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service.get_authorized_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_inflight_observation_does_not_call_provider():
    service = make_service("init")
    assert await service.observe_conversation_caller(**ARGS) == {
        "exists": True, "alive": False, "preparing": True,
    }
    service._instance_service.get_caller_instance_status.assert_not_awaited()
    service._instance_service.refresh_existing_caller_instance.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_runtime_recovery_refused():
    service = make_service()
    service._is_independent_caller.return_value = False
    with pytest.raises(BotNotFoundError):
        await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service.get_existing_caller_instance.assert_not_called()


@pytest.mark.asyncio
async def test_failed_ledger_is_abnormal_without_provider_call():
    service = make_service("failed")
    assert await service.observe_conversation_caller(**ARGS) == {
        "exists": True, "alive": False, "preparing": False,
    }
    service._instance_service.get_caller_instance_status.assert_not_awaited()
