"""PerDomainRuntimeProjection + SkillSetRuntimeProjection offline degradation tests."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.core.skill_center.runtime_projection_contract import (
    ProjectionScope,
    ResolvedCapabilityPlan,
    RuntimeProjectionStatus,
)
from agentclaw.community.core.skill_center.services.runtime_projections.per_domain import (
    PerDomainRuntimeProjection,
)
from agentclaw.community.core.skill_center.services.skill_set_service import (
    SkillSetService,
)


def _make_service() -> SkillSetService:
    with patch(
        "agentclaw.community.core.skill_center.services.skill_set_service.WorkspacePathFactory"
    ):
        svc = SkillSetService(
            skill_repo=MagicMock(),
            skill_set_repo=MagicMock(),
            mcp_center=MagicMock(),
            mcp_config_service=MagicMock(),
            skill_service=MagicMock(),
            bot_repo=MagicMock(),
            path_factory=MagicMock(),
        )
    svc.bot_id = "bot-desktop-1"
    svc.user_id = "user-1"
    svc.entity_id = "entity-1"
    svc.engine_type = "openclaw"
    svc.mcp_center = MagicMock()
    svc.mcp_center.get_mcp_detail.side_effect = lambda code: {"server_code": code}
    svc._resolver = Mock()
    svc._resolver.resolve_for_bot.return_value = SimpleNamespace(bot_id=svc.bot_id)
    device_sync = Mock()
    device_sync.sync_all_mcp_servers.return_value = True
    svc._device_sync_dispatcher = Mock()
    svc._device_sync_dispatcher.dispatch.return_value = device_sync
    svc._mcp_sync_service = MagicMock()
    return svc


@pytest.mark.asyncio
async def test_per_domain_projection_degrades_mid_flight_device_offline_to_pending(caplog):
    """_sync_mcp_delivery -> project_mcps -> _apply_mcp_projection degrades DeviceOfflineError to PENDING with no ERROR/traceback."""
    svc = _make_service()
    svc._mcp_sync_service.sync_mcp_details_for_bot = AsyncMock(
        side_effect=DeviceOfflineError("Device is offline")
    )

    projection = PerDomainRuntimeProjection(skill_delivery=Mock())
    plan = ResolvedCapabilityPlan(
        bot_id=svc.bot_id,
        owner_id=svc.user_id,
        bot={"bot_id": svc.bot_id, "active_engine": "openclaw", "env": "dev"},
        engine="openclaw",
        projection=SimpleNamespace(mcp_server_codes=("mcp.weather",)),
        service=svc,
        effective_cli_items=[],
        effective_mcp_entries=[{"server_code": "mcp.weather"}],
        identity_modes={},
    )
    scope = ProjectionScope(
        skills=False,
        mcp=True,
        claimed_mcp=frozenset({"mcp.weather"}),
    )

    with caplog.at_level(logging.WARNING):
        result = await projection.apply(
            plan=plan, scope=scope, service_factory=Mock()
        )

    assert result.status is RuntimeProjectionStatus.PENDING
    assert result.delivery_uncertain is False
    assert any(issue.code == "MCP_RUNTIME_UNAVAILABLE" for issue in result.issues)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not [r for r in caplog.records if r.exc_info is not None]


@pytest.mark.asyncio
async def test_standalone_sync_mcp_delivery_without_device_sync_returns_false_on_offline(caplog):
    """Standalone sync_mcp_delivery(device_sync=None) returns False quietly on mid-flight DeviceOfflineError."""
    svc = _make_service()
    svc._mcp_sync_service.sync_mcp_details_for_bot = AsyncMock(
        side_effect=DeviceOfflineError("Device is offline")
    )

    with caplog.at_level(logging.WARNING):
        delivered = await svc.sync_mcp_delivery(
            claimed=frozenset({"mcp.weather"}),
            released=frozenset(),
            device_sync=None,
        )

    assert delivered is False
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert not [r for r in caplog.records if r.exc_info is not None]
