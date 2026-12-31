"""Single-target cron write handlers degrade a transport ``DeviceOfflineError``.

The owning transport boundary translates a deterministic "device no longer
exists" condition into the provider-neutral ``DeviceOfflineError`` (a
``RuntimeError``, not a ``DeviceAdapterHTTPStatusError``). Without an explicit
handler the single-target create / update / delete paths would fall through to
``except Exception`` -> ERROR + ``error_code=500``; these tests pin the
``device_unavailable`` (503, WARN) degradation shared with the multi-instance
write fan-out. The handlers are driven via ``__wrapped__`` to bypass the
collaborator interceptor / FastAPI plumbing.
"""

from __future__ import annotations

import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.adapters.http.cron.router import (  # production import
    create_cron,
    delete_cron,
    update_cron,
)
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.adapters.http.cron.schemas import ApiResponse

# The ``cron`` package re-binds ``router`` to a composed APIRouter, so the real
# router module (which owns ``logger`` / ``_resolve_user_identity``) is fetched
# from ``sys.modules``. The handler functions themselves are imported directly
# (they resolve through the module, not the shadowed package attribute).
cron_router = sys.modules["agentclaw.community.adapters.http.cron.router"]


def _patch_around(monkeypatch):
    """Bypass the identity / target-parameter helpers so the test reaches the
    service call (the seam that raises ``DeviceOfflineError``) directly."""
    monkeypatch.setattr(
        cron_router, "_resolve_user_identity", lambda *a, **k: ("u_owner", "Owner")
    )
    monkeypatch.setattr(cron_router, "_target_parameters", lambda *a, **k: {})
    log = MagicMock()
    monkeypatch.setattr(cron_router, "logger", log)
    return log


@pytest.mark.asyncio
async def test_update_cron_device_offline_is_retryable_unavailable(monkeypatch):
    log = _patch_around(monkeypatch)
    request = MagicMock()
    request.json = AsyncMock(return_value={"enabled": False})
    service = MagicMock()
    service.update_cron = AsyncMock(
        side_effect=DeviceOfflineError("device no longer available")
    )

    response = await update_cron.__wrapped__(
        task_id="t1",
        request=request,
        bot_id="bot1",
        owner_id="u_owner",
        runtime_stage="draft",
        device_uuid=None,
        operator_id=None,
        user=MagicMock(staffId="u_owner"),
        service=service,
        bot_service=MagicMock(),
    )

    assert isinstance(response, ApiResponse)
    assert response.success is False
    assert response.error_code == 503
    assert response.failed_targets == [
        {
            "bot_id": "bot1",
            "reason": "device_unavailable",
            "message": "device no longer available",
        }
    ]
    # Degraded at WARNING; must not escalate to the ERROR-level 500 path.
    log.warning.assert_called_once()
    log.error.assert_not_called()


@pytest.mark.asyncio
async def test_create_cron_device_offline_is_retryable_unavailable(monkeypatch):
    log = _patch_around(monkeypatch)
    request = MagicMock()
    request.json = AsyncMock(return_value={"bot_id": "bot1"})
    service = MagicMock()
    service.create_cron = AsyncMock(
        side_effect=DeviceOfflineError("device no longer available")
    )

    response = await create_cron.__wrapped__(
        request=request,
        user=MagicMock(staffId="u_owner"),
        service=service,
        bot_service=MagicMock(),
    )

    assert isinstance(response, ApiResponse)
    assert response.success is False
    assert response.error_code == 503
    assert response.failed_targets == [
        {
            "bot_id": "bot1",
            "reason": "device_unavailable",
            "message": "device no longer available",
        }
    ]
    log.warning.assert_called_once()
    log.error.assert_not_called()


@pytest.mark.asyncio
async def test_delete_cron_device_offline_is_retryable_unavailable(monkeypatch):
    log = _patch_around(monkeypatch)
    service = MagicMock()
    service.delete_cron = AsyncMock(
        side_effect=DeviceOfflineError("device no longer available")
    )

    response = await delete_cron.__wrapped__(
        task_id="t1",
        bot_id="bot1",
        owner_id="u_owner",
        runtime_stage="draft",
        device_uuid=None,
        operator_id=None,
        user=MagicMock(staffId="u_owner"),
        service=service,
        bot_service=MagicMock(),
    )

    assert isinstance(response, ApiResponse)
    assert response.success is False
    assert response.error_code == 503
    assert response.failed_targets == [
        {
            "bot_id": "bot1",
            "reason": "device_unavailable",
            "message": "device no longer available",
        }
    ]
    log.warning.assert_called_once()
    log.error.assert_not_called()
