"""Checked-read semantics of ``ChannelService.sync_channel_to_openclaw``.

A transiently unavailable in-container runtime (e.g. an engine that has not
finished initializing and answers its file API with HTTP 5xx) must propagate
as a runtime error — never be flattened into "file missing". These cases pin
the load side of the openclaw channel sync:

* a runtime read failure propagates (``SandboxFileReadError``) instead of
  being misreported as ``FileNotFoundError``;
* a positively confirmed absence (checked read returns ``None``) still
  surfaces as ``FileNotFoundError`` — the historical wording contract;
* the happy path reads through the checked seam and writes the merged
  artifact back.

Reuses the mock fixtures of ``test_channel_service.py`` (same DI shape, same
constructor) so the service under test here is identical to the one covered
there — the split keeps this suite below the repo's per-file size guard.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.plugin_api.sandbox_runtime import SandboxFileReadError

# Re-export the mock fixtures into this module's collection scope (same
# pattern as the teclaw-delivery suite re-exporting framework fixtures).
from tests.community.core.channel.test_channel_service import (  # noqa: F401
    channel_service,
    mock_bcs_client,
    mock_bot_service,
    mock_device_fs_dispatcher,
    mock_device_sync_dispatcher,
    mock_repository,
    mock_resolver,
)

from agentclaw.community.core.channel.models import ChannelRecord  # noqa: F401


def _channel_record(channel_id: int) -> ChannelRecord:
    from tests.community.core.channel.test_channel_service import _make_channel_record

    return _make_channel_record(channel_id=channel_id, stage="draft")


@pytest.mark.asyncio
async def test_sync_runtime_read_error_propagates_not_file_missing(
    channel_service,
    mock_repository,
    mock_bot_service,
    mock_device_fs_dispatcher,
):
    """A runtime read failure (engine 5xx) propagates, not masquerading as absence."""
    mock_repository.get_by_id.return_value = _channel_record(11)
    mock_bot_service.get_bot_work_path.return_value = Path("/tmp/bot")

    device_fs = MagicMock()
    device_fs.read_file_checked = AsyncMock(
        side_effect=SandboxFileReadError("ARCA file read failed")
    )
    mock_device_fs_dispatcher.dispatch.return_value = device_fs

    with pytest.raises(SandboxFileReadError):
        await channel_service.sync_channel_to_openclaw(11, action="apply")


@pytest.mark.asyncio
async def test_sync_confirmed_absence_keeps_file_not_found(
    channel_service,
    mock_repository,
    mock_bot_service,
    mock_device_fs_dispatcher,
):
    """A confirmed absence (checked read returns None) still raises FileNotFoundError."""
    mock_repository.get_by_id.return_value = _channel_record(12)
    mock_bot_service.get_bot_work_path.return_value = Path("/tmp/bot")

    device_fs = MagicMock()
    device_fs.read_file_checked = AsyncMock(return_value=None)
    mock_device_fs_dispatcher.dispatch.return_value = device_fs

    with pytest.raises(FileNotFoundError, match="JSON config file not found"):
        await channel_service.sync_channel_to_openclaw(12, action="remove")


@pytest.mark.asyncio
async def test_sync_reads_via_checked_and_writes_back(
    channel_service,
    mock_repository,
    mock_bot_service,
    mock_device_fs_dispatcher,
):
    """The happy path reads through the checked seam and writes the artifact back."""
    template = json.dumps(
        {"channels": {"dingtalk": {"enabled": True, "accounts": {}}}}
    ).encode("utf-8")

    mock_repository.get_by_id.return_value = _channel_record(13)
    mock_bot_service.get_bot_work_path.return_value = Path("/tmp/bot")

    device_fs = MagicMock()
    device_fs.read_file_checked = AsyncMock(return_value=template)
    device_fs.write_file = AsyncMock()
    mock_device_fs_dispatcher.dispatch.return_value = device_fs

    result = await channel_service.sync_channel_to_openclaw(13, action="apply")

    assert result is True
    device_fs.read_file_checked.assert_awaited_once()
    device_fs.write_file.assert_awaited_once()
