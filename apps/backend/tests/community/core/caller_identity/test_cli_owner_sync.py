"""Request-local CLI identities survive sparse owner-row deletion."""

from copy import deepcopy
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.caller_identity.contracts import (
    CallerCliSyncError,
    CliCallTypeMutationResult,
    McpCallType,
)
from agentclaw.community.core.caller_identity.service import CallerIdentityService
from agentclaw.community.core.mcp.services.cli_passport_scope import CliPassportScopeReconciler


def _world(cli_code: str, *, explicit_caller: bool = True) -> SimpleNamespace:
    bot = {
        "id": 1, "bot_id": "bot-1", "owner_id": "owner-1",
        "bot_type": "service", "status": "ACTIVE", "active_engine": "openclaw",
        "entity_id": "entity-1", "entity_type": "staff", "call_type": "caller",
    }
    sparse = {"local-cli": McpCallType.CALLER}
    if explicit_caller:
        sparse[cli_code] = McpCallType.CALLER
    passport_state = {
        "clis": [
            {"cli_code": cli_code, "identity_mode": "caller", "cli_name": "Target", "cli_desc": "Description"},
            {"cli_code": "historical-cli", "identity_mode": "caller"},
            {"cli_code": "local-cli", "identity_mode": "owner"},
            {"cli_code": "owner-cli", "identity_mode": "owner"},
        ],
        "mcps": [
            {"mcp_code": "historical-mcp", "identity_mode": "caller", "mcp_name": "Retained"},
            {"mcp_code": "local-mcp", "identity_mode": "owner"},
            {"mcp_code": "owner-mcp", "identity_mode": "owner"},
        ],
        "credentials": {"token": "synthetic-private-value"},
    }
    repository = MagicMock()
    repository.list_draft_cli_call_types.side_effect = lambda *_: sparse
    repository.list_draft_call_types.return_value = {"local-mcp": McpCallType.CALLER}

    def replace(**kwargs):
        previous = sparse.get(cli_code)
        if kwargs["call_type"] is McpCallType.OWNER:
            sparse.pop(cli_code, None)
        else:
            sparse[cli_code] = kwargs["call_type"]
        return CliCallTypeMutationResult(
            previous_explicit_call_type=previous, revision=2,
            bot_call_type=McpCallType.CALLER, caller_config_revision=3,
        )

    def compensate(**kwargs):
        sparse[cli_code] = kwargs["previous_explicit_call_type"]
        return True

    repository.replace_draft_cli_call_type.side_effect = replace
    repository.compensate_draft_cli_call_type.side_effect = compensate
    passport = MagicMock()
    passport.query_agent_passport.side_effect = lambda *_: deepcopy(passport_state)
    passport.update_cli_identity_to_agent_principal.side_effect = (
        lambda *, cli_items, **_: passport_state.update(clis=cli_items)
    )
    cli_collector = MagicMock()
    cli_collector.collect_bot_active_clis.return_value = {cli_code, "local-cli"}
    bot_repository = MagicMock()
    bot_repository.get_by_id_and_entity.return_value = bot
    reconciler = CliPassportScopeReconciler(
        passport_plugin=passport, bot_repository=bot_repository, identity_repository=repository,
    )
    lock_repository = MagicMock()
    lock_repository.get_by_key.return_value = None
    mcp_provider = MagicMock()
    mcp_provider.collect_bot_active_mcps.return_value = [{"server_code": "local-mcp"}]
    service = CallerIdentityService(
        session_validator=MagicMock(),
        bot_repository=bot_repository, collaborator_repository=MagicMock(),
        lock_repository=lock_repository, mcp_provider=mcp_provider,
        repository=repository, mcp_sync_service=MagicMock(),
        passport_plugin=passport, cli_scope_reconciler=reconciler, cli_collector=cli_collector,
        bcs_caller_sync=MagicMock(),
    )
    return SimpleNamespace(
        bot=bot, sparse=sparse, passport_state=passport_state, repository=repository,
        passport=passport, reconciler=reconciler, service=service,
    )


async def _update(world, cli_code, mode):
    return await world.service.update_cli_call_type(
        bot_id="bot-1", cli_code=cli_code, call_type=mode,
        actor_id="owner-1", entity_id="entity-1",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("cli_code", ["dataphin", "deepinsight-cli", "custom-cli"])
@pytest.mark.parametrize("explicit_caller", [True, False])
async def test_owner_intent_replaces_only_target_identity(cli_code, explicit_caller, caplog):
    world = _world(cli_code, explicit_caller=explicit_caller)
    with caplog.at_level(logging.INFO):
        result = await _update(world, cli_code, McpCallType.OWNER)

    assert result.call_type is McpCallType.OWNER
    assert result.bot_call_type is McpCallType.CALLER
    assert cli_code not in world.sparse
    request = world.passport.update_cli_identity_to_agent_principal.call_args.kwargs
    clis = {item["cli_code"]: item for item in request["cli_items"]}
    assert clis[cli_code] == {
        "cli_code": cli_code, "identity_mode": "owner", "cli_name": "Target", "cli_desc": "Description",
    }
    assert clis["historical-cli"]["identity_mode"] == "caller"
    assert clis["local-cli"]["identity_mode"] == "owner"
    assert clis["owner-cli"]["identity_mode"] == "owner"
    assert set(request) == {"bot_id", "user_id", "cli_items"}
    world.passport.update_passport.assert_not_called()
    assert "cli_identity_modes=" in caplog.text
    assert f"'{cli_code}': 'owner'" in caplog.text
    assert "agentpass_cli_scope_update_succeeded" in caplog.text
    assert "cli_call_type_update_succeeded" in caplog.text
    assert "synthetic-private-value" not in caplog.text


@pytest.mark.asyncio
async def test_owner_to_caller_still_updates_passport():
    world = _world("custom-cli", explicit_caller=False)
    world.passport_state["clis"][0]["identity_mode"] = "owner"
    result = await _update(world, "custom-cli", McpCallType.CALLER)
    assert result.call_type is McpCallType.CALLER
    assert world.sparse["custom-cli"] is McpCallType.CALLER
    assert world.passport.update_cli_identity_to_agent_principal.call_args.kwargs["cli_items"][0]["identity_mode"] == "caller"


def test_bootstrap_without_intent_keeps_historical_caller():
    world = _world("custom-cli", explicit_caller=False)
    world.reconciler.reconcile(bot=world.bot)
    assert world.passport.update_cli_identity_to_agent_principal.call_args.kwargs["cli_items"][0]["identity_mode"] == "caller"


def test_superseded_explicit_intent_leaves_current_passport_identity():
    world = _world("custom-cli")
    with pytest.raises(ValueError, match="CLI identity changed"):
        world.reconciler.ensure_cli_grants(
            bot=world.bot,
            items=[{"cli_code": "custom-cli", "identity_mode": "owner"}],
            require_draft_identity=True,
        )
    world.passport.update_cli_identity_to_agent_principal.assert_not_called()
    assert world.sparse["custom-cli"] is McpCallType.CALLER


def test_recompute_synchronizes_before_the_bot_fence_and_reads_locked_bot_scope():
    world = _world("custom-cli")
    provider = world.service._mcp_provider
    locked_bot = {**world.bot, "owner_id": "current-owner"}

    def recompute(*, bot_pk, collect_effective_codes):
        assert bot_pk == world.bot["id"]
        provider.synchronize_bot_installations.assert_called_once_with(
            bot_id="bot-1", entity_id="entity-1",
        )
        assert collect_effective_codes(locked_bot) == ({"local-mcp"}, {"custom-cli", "local-cli"})
        return McpCallType.OWNER, 4, "current-owner"

    world.repository.recompute_draft_call_type.side_effect = recompute
    world.service.recompute_after_cli_change(world.bot)

    provider.collect_bot_active_mcps.assert_called_once_with(
        entity_id="entity-1", bot_id="bot-1", user_id="current-owner",
        entity_type="staff", engine_type="openclaw", committed_bot=locked_bot,
    )
    world.service._bcs_caller_sync.sync_caller_config.assert_called_once_with(
        bot_id="bot-1", owner_id="current-owner", enabled=False, source_revision=4,
    )


@pytest.mark.asyncio
async def test_failed_owner_sync_restores_sparse_caller_and_logs_no_secret(caplog):
    world = _world("custom-cli")
    world.passport.update_cli_identity_to_agent_principal.side_effect = RuntimeError("synthetic-private-value")
    with caplog.at_level(logging.INFO), pytest.raises(CallerCliSyncError):
        await _update(world, "custom-cli", McpCallType.OWNER)
    assert world.sparse["custom-cli"] is McpCallType.CALLER
    world.repository.compensate_draft_cli_call_type.assert_called_once()
    compensation = world.repository.compensate_draft_cli_call_type.call_args.kwargs
    assert compensation["previous_explicit_call_type"] is McpCallType.CALLER
    assert compensation["expected_revision"] == 2
    assert compensation["expected_caller_config_revision"] == 3
    assert world.passport.update_cli_identity_to_agent_principal.call_args.kwargs["cli_items"][0]["identity_mode"] == "owner"
    for event in ("agentpass_cli_scope_update_requested", "agentpass_cli_scope_update_failed", "cli_call_type_update_compensated", "cli_call_type_update_failed"):
        assert event in caplog.text
    assert "RuntimeError" in caplog.text
    assert "cli_call_type_update_succeeded" not in caplog.text
    assert "agentpass_cli_scope_update_succeeded" not in caplog.text
    assert "synthetic-private-value" not in caplog.text
