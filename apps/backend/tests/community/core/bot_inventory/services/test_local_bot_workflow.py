"""Unit tests for local Bot workflow filtering."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from agentclaw.community.core.bot_inventory.adapters.noop_business_space import (
    NoopBusinessSpaceContext,
)
from agentclaw.community.core.bot_inventory.errors import (
    BotInventoryOperationNotAllowedError,
    BotInventoryUpstreamError,
)
from agentclaw.community.core.bot_inventory.services.local_bot_workflow import (
    LocalBotWorkflowService,
)
from agentclaw.community.core.bot_inventory.types import (
    LocalBotCreateCommand,
)
from agentclaw.community.core.desktop_bot.errors import DesktopBotServiceError


@pytest.mark.unit
def test_grant_filter_precedes_local_pagination_and_total() -> None:
    desktop = MagicMock()
    desktop.list_user_bots.return_value = [
        {
            "bot_id": f"l{i}",
            "bot_name": f"Local {i}",
            "active_engine": "openclaw",
        }
        for i in range(1, 5)
    ]
    workflow = LocalBotWorkflowService(
        desktop_service=desktop,
        business_space=NoopBusinessSpaceContext(),
        passport_plugin=MagicMock(),
        auth_relationship_plugin=MagicMock(),
    )

    total, rows = workflow.list_bots(
        owner_id="u1",
        header_space_id=None,
        keyword=None,
        engine=None,
        bot_ids=["l1", "l3", "l4"],
        page=2,
        page_size=2,
    )

    assert total == 3
    assert [row["bot_id"] for row in rows] == ["l4"]


@pytest.mark.unit
def test_restart_does_not_reclassify_unexpected_errors() -> None:
    desktop = MagicMock()
    error = RuntimeError("unexpected implementation failure")
    desktop.restart.side_effect = error
    workflow = LocalBotWorkflowService(
        desktop_service=desktop,
        business_space=NoopBusinessSpaceContext(),
        passport_plugin=MagicMock(),
        auth_relationship_plugin=MagicMock(),
    )

    with pytest.raises(RuntimeError) as caught:
        workflow.restart(owner_id="u1", header_space_id=None, bot_id="l1")

    assert caught.value is error
    desktop.verify_ownership.assert_called_once_with(bot_id="l1", user_id="u1")


@pytest.mark.unit
def test_restart_accepts_port_error_subclasses_from_another_implementation() -> None:
    class AlternateDesktopError(DesktopBotServiceError):
        pass

    desktop = MagicMock()
    desktop.restart.side_effect = AlternateDesktopError("alternate upstream failure")
    workflow = LocalBotWorkflowService(
        desktop_service=desktop,
        business_space=NoopBusinessSpaceContext(),
        passport_plugin=MagicMock(),
        auth_relationship_plugin=MagicMock(),
    )

    with pytest.raises(BotInventoryUpstreamError):
        workflow.restart(owner_id="u1", header_space_id=None, bot_id="l1")


def _issued_workflow(desktop) -> LocalBotWorkflowService:
    """Poll workflow against a desktop port whose passport has already issued."""
    passport = MagicMock()
    passport.query_auth_status.return_value = {"status": "ISSUED"}
    return LocalBotWorkflowService(
        desktop_service=desktop,
        business_space=NoopBusinessSpaceContext(),
        passport_plugin=passport,
        auth_relationship_plugin=MagicMock(),
    )


@pytest.mark.unit
def test_issued_bot_payload_carries_command_display_fields() -> None:
    # The desktop creation contract returns identifier fields only; the ISSUED
    # payload must still name the bot, or the router serializes ``bot_name: ""``
    # and the frontend falls back to its unnamed-Bot label in the create toast.
    desktop = MagicMock()
    desktop.create_after_authorization.return_value = {
        "bot_uuid": "uuid-1",
        "binding_id": 7,
        "bot_id": "l1",
        "agent_code": "agent-1",
    }
    workflow = _issued_workflow(desktop)

    result = workflow.poll_auth_status(
        owner_id="u1",
        header_space_id=None,
        bot_id="l1",
        command=LocalBotCreateCommand(
            bot_name="My Local Bot",
            bot_desc="desc",
            machine_id="m1",
            mount_path="/workspace",
            avatar_url="https://cdn/avatar.png",
            engine="hermes",
        ),
    )

    assert result.status == "ISSUED"
    assert result.bot["bot_id"] == "l1"
    assert result.bot["bot_name"] == "My Local Bot"
    assert result.bot["bot_desc"] == "desc"
    assert result.bot["engine"] == "hermes"
    assert result.bot["machine_id"] == "m1"
    assert result.bot["mount_path"] == "/workspace"
    assert result.bot["avatar_url"] == "https://cdn/avatar.png"
    assert result.bot["agent_code"] == "agent-1"
    assert result.bot["binding_id"] == 7


@pytest.mark.unit
def test_issued_bot_payload_prefers_upstream_display_fields() -> None:
    # Display keys come from the command only as defaults; a richer upstream
    # result that already carries a display field stays authoritative.
    desktop = MagicMock()
    desktop.create_after_authorization.return_value = {
        "bot_id": "l1",
        "agent_code": "agent-1",
        "bot_name": "Persisted Name",
    }
    workflow = _issued_workflow(desktop)

    result = workflow.poll_auth_status(
        owner_id="u1",
        header_space_id=None,
        bot_id="l1",
        command=LocalBotCreateCommand(bot_name="Typed Name", machine_id="m1"),
    )

    assert result.bot["bot_name"] == "Persisted Name"


@pytest.mark.unit
def test_poll_auth_status_rejects_engine_that_cannot_run_local() -> None:
    workflow = _issued_workflow(MagicMock())

    with pytest.raises(BotInventoryOperationNotAllowedError):
        workflow.poll_auth_status(
            owner_id="u1",
            header_space_id=None,
            bot_id="l1",
            command=LocalBotCreateCommand(bot_name="N", machine_id="m1", engine="teclaw"),
        )
