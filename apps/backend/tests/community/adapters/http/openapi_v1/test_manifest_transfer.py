from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.adapters.http.openapi_v1.bots import config_manifest, config_manifest_apply


@pytest.mark.asyncio
@pytest.mark.parametrize("put", [False, True])
@pytest.mark.parametrize("preview", [False, True])
async def test_current_owner_address_preserves_manifest_workspace(monkeypatch, put, preview):
    module = config_manifest if put else config_manifest_apply
    bots, applies = MagicMock(), MagicMock()
    bots.get_bot.return_value = {"owner_id": "new-owner", "entity_id": "original-creator"}
    applies.dry_run = AsyncMock()
    applies.start_apply.return_value.apply_id = "a" * 32
    applies.start_apply.return_value.status.value = "RUNNING"
    monkeypatch.setattr(module, "envelope", lambda data, request: data)
    monkeypatch.setattr(module, "apply_payload", MagicMock())
    args = dict(
        bot_id="bot_1", request=MagicMock(), actor_id="collaborator", owner_id="new-owner",
        caller=MagicMock(is_application=False), principal=MagicMock(), dry_run=preview,
        bot_service=bots, apply_service=applies,
    )
    if put:
        for name in ("assert_from_bot_source_access", "manifest_payload", "put_warnings"):
            monkeypatch.setattr(module, name, MagicMock())
        await config_manifest.update_bot_config_manifest(body=MagicMock(), manifest_service=MagicMock(), **args)
    else:
        await config_manifest_apply.apply_bot_config_manifest(response=MagicMock(), **args)
    bots.get_bot.assert_called_once_with("bot_1", "new-owner")
    call = (applies.dry_run if preview else applies.start_apply).call_args.kwargs
    assert call["entity_id"] == call["owner_id"] == "original-creator"
    assert call["actor_id"] == "collaborator"
    assert call["bot"]["owner_id"] == "new-owner"
