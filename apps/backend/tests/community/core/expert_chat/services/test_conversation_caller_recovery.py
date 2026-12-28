from unittest.mock import AsyncMock, MagicMock

from contextlib import nullcontext
from agentclaw.community.core.expert_chat.services.caller_lifecycle import CallerLifecycleMixin

import pytest

from agentclaw.community.core.expert_chat.errors import BotNotFoundError
from agentclaw.community.core.expert_chat.services.expert_chat_caller_sessions import ExpertChatCallerSessionsMixin


def make_service(status="success", *, alive=False):
    service = ExpertChatCallerSessionsMixin()
    bot = {"bot_id": "bot", "owner_id": "owner", "status": "ACTIVE"}
    service._find_chat_bot = MagicMock(return_value=bot)
    service._online_chat_binding = MagicMock(return_value=1)
    service._is_independent_caller = MagicMock(return_value=True)
    service._instance_service = CallerLifecycleMixin()
    service._instance_service._caller_lifecycle_lock = MagicMock(return_value=nullcontext(True))
    service._instance_service.get_existing_caller_instance = MagicMock()
    instance = {"status": status, "ext": {"bot_uuid": "runtime"}}
    service._instance_service.get_existing_caller_instance.return_value = instance
    service._instance_service._refresh_existing_caller_instance = AsyncMock(return_value=instance)
    service._instance_service._get_caller_connection = AsyncMock(return_value={"need_poll": True})
    service._instance_service.get_caller_instance_status = AsyncMock(return_value={"exists": True, "alive": alive})
    return service


ARGS = {"user_id": "human", "bot_id": "bot", "owner_id": "entity"}


@pytest.mark.asyncio
async def test_restart_targets_only_current_subject():
    service = make_service()
    assert not await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service._get_caller_connection.assert_awaited_once_with(
        "human", "bot", "owner", force_upgrade=True, iam_token=None,
    )


@pytest.mark.asyncio
async def test_poll_does_not_restart_or_allocate():
    service = make_service("init")
    assert not await service.recover_caller_instance(**ARGS, poll=True)
    service._instance_service._refresh_existing_caller_instance.assert_awaited_once_with("human", "bot", "owner", None)
    service._instance_service._get_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_healthy_instance_is_not_restarted_by_stale_click():
    service = make_service(alive=True)
    assert await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service._get_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_inflight_observation_does_not_call_provider():
    service = make_service("init")
    assert await service.observe_conversation_caller(**ARGS) == {
        "exists": True, "alive": False, "preparing": True,
    }
    service._instance_service.get_caller_instance_status.assert_not_awaited()
    service._instance_service._refresh_existing_caller_instance.assert_not_awaited()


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


@pytest.mark.asyncio
@pytest.mark.parametrize("alive", [True, False])
async def test_observe_existing_instance_reports_actual_health(alive):
    service = make_service(alive=alive)
    assert await service.observe_conversation_caller(**ARGS) == {
        "exists": True, "alive": alive, "preparing": False,
    }
    service._instance_service.get_caller_instance_status.assert_awaited_once_with(
        user_id="human", bot_id="bot", owner_id="owner",
    )
    service._instance_service._refresh_existing_caller_instance.assert_not_awaited()
    service._instance_service._get_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_runtime_observation_refused():
    service = make_service()
    service._is_independent_caller.return_value = False
    with pytest.raises(BotNotFoundError):
        await service.observe_conversation_caller(**ARGS)
    service._instance_service.get_existing_caller_instance.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("instance", [None, {"ext": {"bot_uuid": ""}}])
async def test_recovery_without_existing_uuid_refuses_allocation(instance):
    service = make_service()
    service._instance_service.get_existing_caller_instance.return_value = instance
    with pytest.raises(BotNotFoundError):
        await service.recover_caller_instance(**ARGS, poll=False)
    service._instance_service._get_caller_connection.assert_not_awaited()
    service._instance_service._refresh_existing_caller_instance.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("instance", [None, {"status": "failed"}])
async def test_failed_recovery_poll_does_not_restart(instance):
    from agentclaw.community.core.expert_chat.errors import ConnectionError

    service = make_service("init")
    service._instance_service._refresh_existing_caller_instance.return_value = instance
    with pytest.raises(ConnectionError, match="Caller recovery failed"):
        await service.recover_caller_instance(**ARGS, poll=True)
    service._instance_service._get_caller_connection.assert_not_awaited()
    service._instance_service.get_caller_instance_status.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("alive", [True, False])
async def test_completed_publication_requires_healthy_runtime(alive):
    service = make_service("init", alive=alive)
    service._instance_service._refresh_existing_caller_instance.return_value = {"status": "success"}
    assert await service.recover_caller_instance(**ARGS, poll=True) is alive
    service._instance_service.get_caller_instance_status.assert_awaited_once_with(
        user_id="human", bot_id="bot", owner_id="owner",
    )
    service._instance_service._get_caller_connection.assert_not_awaited()


@pytest.mark.asyncio
async def test_immediate_restart_completion_rechecks_health():
    service = make_service()
    service._instance_service._get_caller_connection.return_value = {"need_poll": False}
    service._instance_service.get_caller_instance_status.side_effect = [
        {"exists": True, "alive": False},
        {"exists": True, "alive": True},
    ]
    assert await service.recover_caller_instance(**ARGS, poll=False)
    assert service._instance_service.get_caller_instance_status.await_count == 2
