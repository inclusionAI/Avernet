"""Caller Identity service mutations across Passport, BCS and the draft lock."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.caller_identity.contracts import (
    CallerBcsSyncError,
    CallerIdentityAmbiguousError,
    CallerIdentityEngineChangedError,
    CallerIdentityLockMismatchError,
    CallerIdentityReadOnlyError,
    CallerLockEpochError,
    CallerMcpNotFoundError,
    CallerMcpSyncError,
    CliCallTypeMutationResult,
    DraftCallTypeMutationResult,
    McpCallType,
)
from tests.community.core.caller_identity.test_service import _bot, _service


@pytest.mark.asyncio
async def test_mcp_update_syncs_complete_identity_manifest_to_agent_principal() -> None:
    service, deps = _service(bot=_bot())
    deps.bot_repository.get_by_id_and_entity.return_value = _bot()
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar", "name": "Calendar"},
        {"server_code": "documents", "name": "Documents"},
    ]
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=1,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.return_value = {
        "success": True,
    }

    result = await service.update_mcp_call_type(
        bot_id="bot-1",
        server_code="calendar",
        call_type=McpCallType.CALLER,
        actor_id="owner-1",
        lock_epoch=7,
        entity_id="entity-1",
    )

    assert result.bot_call_type == McpCallType.CALLER
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.assert_awaited_once_with(
        user_id="owner-1",
        entity_id="entity-1",
        bot_id="bot-1",
        entity_type="staff",
        engine_type="openclaw",
        active_mcps=[
            {"server_code": "calendar", "name": "Calendar"},
            {"server_code": "documents", "name": "Documents"},
        ],
        identity_modes={"calendar": McpCallType.CALLER},
    )
    deps.bot_repository.get_by_id_and_entity.assert_called_once_with(
        "bot-1", "entity-1"
    )


@pytest.mark.asyncio
async def test_mcp_update_pushes_caller_snapshot_to_bcs() -> None:
    service, deps = _service(bot=_bot())
    deps.bot_repository.get_by_id_and_entity.return_value = _bot()
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar", "name": "Calendar"},
    ]
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=5,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.return_value = {
        "success": True,
    }

    await service.update_mcp_call_type(
        bot_id="bot-1",
        server_code="calendar",
        call_type=McpCallType.CALLER,
        actor_id="owner-1",
        lock_epoch=7,
        entity_id="entity-1",
    )

    deps.bcs_caller_sync.sync_caller_config.assert_called_once_with(
        bot_id="bot-1",
        owner_id="owner-1",
        enabled=True,
        source_revision=5,
    )


@pytest.mark.asyncio
async def test_mcp_update_folds_owner_aggregate_to_disabled_bcs_snapshot() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = None
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=McpCallType.CALLER,
        bot_call_type=McpCallType.OWNER,
        revision=6,
    )
    deps.repository.list_draft_call_types.return_value = {}
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.return_value = {
        "success": True,
    }

    await service.update_mcp_call_type(
        bot_id="bot-1",
        server_code="calendar",
        call_type=McpCallType.OWNER,
        actor_id="owner-1",
    )

    deps.bcs_caller_sync.sync_caller_config.assert_called_once_with(
        bot_id="bot-1",
        owner_id="owner-1",
        enabled=False,
        source_revision=6,
    )


@pytest.mark.asyncio
async def test_mcp_update_bcs_sync_failure_raises_without_compensation() -> None:
    # BCS 同步失败 → 整体失败传播(CallerBcsSyncError),但 Agent Principal
    # 同步已经成功,补偿绝不能跑(补偿只回滚引擎侧失败)。
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = None
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=1,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.return_value = {
        "success": True,
    }
    deps.bcs_caller_sync.sync_caller_config.side_effect = CallerBcsSyncError()

    with pytest.raises(CallerBcsSyncError):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
        )

    deps.repository.compensate_draft_call_type.assert_not_called()


@pytest.mark.asyncio
async def test_cli_update_bcs_sync_failure_raises_without_compensation() -> None:
    # BCS 同步失败在 CLI 路径同样整体传播,且绝不触发 CLI 补偿
    # (_compensate_cli_after_sync_failure 只回滚 Passport scope 失败);
    # 成功日志也不得出现。
    service, deps = _service(bot=_bot())
    deps.repository.replace_draft_cli_call_type.return_value = CliCallTypeMutationResult(
        previous_explicit_call_type=None,
        revision=2,
        bot_call_type=McpCallType.CALLER,
        caller_config_revision=7,
    )
    deps.mcp_provider.collect_bot_active_mcps.return_value = []
    deps.bcs_caller_sync.sync_caller_config.side_effect = CallerBcsSyncError()

    with patch(
        "agentclaw.community.core.caller_identity.service.logger"
    ) as logger:
        with pytest.raises(CallerBcsSyncError):
            await service.update_cli_call_type(
                bot_id="bot-1",
                cli_code="dataphin",
                call_type=McpCallType.CALLER,
                actor_id="owner-1",
                entity_id="entity-1",
            )

    deps.repository.compensate_draft_cli_call_type.assert_not_called()
    logged = " ".join(str(call) for call in logger.method_calls)
    assert "cli_call_type_update_succeeded" not in logged


@pytest.mark.asyncio
async def test_mcp_update_without_lock_epoch_allows_unlocked_owner() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = None
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=1,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.return_value = {
        "success": True,
    }

    result = await service.update_mcp_call_type(
        bot_id="bot-1",
        server_code="calendar",
        call_type=McpCallType.CALLER,
        actor_id="owner-1",
    )

    assert result.bot_call_type is McpCallType.CALLER
    assert deps.repository.replace_draft_call_type.call_args.kwargs["lock_epoch"] is None


@pytest.mark.asyncio
async def test_mcp_update_without_lock_epoch_rejects_existing_lock() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )

    with pytest.raises(CallerLockEpochError):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
        )

    deps.repository.replace_draft_call_type.assert_not_called()


@pytest.mark.asyncio
async def test_mcp_update_rejects_ambiguous_bot_id_without_entity_id() -> None:
    service, deps = _service(bot=_bot())
    deps.bot_repository.get_unique_by_id.side_effect = BotLookupAmbiguousError

    with pytest.raises(CallerIdentityAmbiguousError):
        await service.update_mcp_call_type(
            bot_id="default",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
            lock_epoch=7,
        )

    deps.bot_repository.get_by_id_and_owner.assert_not_called()
    deps.mcp_provider.collect_bot_active_mcps.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("active_mcps", "lock", "expected_error"),
    [
        ([], None, CallerMcpNotFoundError),
        (
            [{"server_code": "calendar"}],
            SimpleNamespace(holder_user_id="other-user", id=7),
            CallerLockEpochError,
        ),
    ],
)
async def test_mcp_update_rejects_missing_mcp_and_stale_lock(
    active_mcps: list[dict[str, str]],
    lock: SimpleNamespace | None,
    expected_error: type[Exception],
) -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = active_mcps
    deps.lock_repository.get_by_key.return_value = lock

    with pytest.raises(expected_error):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
            lock_epoch=7,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repository_error", "expected_error"),
    [
        (CallerIdentityLockMismatchError(), CallerLockEpochError),
        (CallerIdentityEngineChangedError(), CallerIdentityReadOnlyError),
        (TypeError("transactional session is unavailable"), TypeError),
        (ValueError("persisted call type is corrupt"), ValueError),
    ],
)
async def test_mcp_update_only_maps_repository_domain_errors(
    repository_error: Exception,
    expected_error: type[Exception],
) -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )
    deps.repository.replace_draft_call_type.side_effect = repository_error

    with pytest.raises(expected_error):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
            lock_epoch=7,
        )


@pytest.mark.asyncio
async def test_mcp_update_compensates_when_agent_principal_sync_fails() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=3,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.side_effect = (
        RuntimeError("Agent Principal unavailable")
    )
    deps.repository.compensate_draft_call_type.return_value = SimpleNamespace(
        applied=True,
        revision=4,
    )

    with pytest.raises(CallerMcpSyncError):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
            lock_epoch=7,
        )

    assert (
        deps.repository.compensate_draft_call_type.call_args.kwargs["expected_revision"]
        == 3
    )


@pytest.mark.asyncio
async def test_mcp_update_without_epoch_stops_compensation_when_lock_appears() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = None
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=3,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.side_effect = (
        RuntimeError("Agent Principal unavailable")
    )
    deps.repository.compensate_draft_call_type.side_effect = (
        CallerIdentityLockMismatchError
    )

    with pytest.raises(CallerMcpSyncError):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
        )

    assert deps.repository.compensate_draft_call_type.call_args.kwargs["lock_epoch"] is None


@pytest.mark.asyncio
async def test_mcp_update_keeps_sync_error_when_compensation_fails() -> None:
    service, deps = _service(bot=_bot())
    deps.mcp_provider.collect_bot_active_mcps.return_value = [
        {"server_code": "calendar"}
    ]
    deps.lock_repository.get_by_key.return_value = SimpleNamespace(
        holder_user_id="owner-1",
        id=7,
    )
    deps.repository.replace_draft_call_type.return_value = DraftCallTypeMutationResult(
        previous_explicit_call_type=None,
        bot_call_type=McpCallType.CALLER,
        revision=3,
    )
    deps.repository.list_draft_call_types.return_value = {
        "calendar": McpCallType.CALLER,
    }
    deps.mcp_sync_service.sync_mcp_identity_to_agent_principal.side_effect = (
        RuntimeError("Agent Principal unavailable")
    )
    deps.repository.compensate_draft_call_type.side_effect = RuntimeError(
        "compensation unavailable"
    )

    with pytest.raises(CallerMcpSyncError):
        await service.update_mcp_call_type(
            bot_id="bot-1",
            server_code="calendar",
            call_type=McpCallType.CALLER,
            actor_id="owner-1",
            lock_epoch=7,
        )

    deps.repository.compensate_draft_call_type.assert_called_once()
