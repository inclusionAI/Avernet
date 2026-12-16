"""Workspace selection for legacy resource rows."""

import asyncio
from unittest.mock import Mock

import pytest

from agentclaw.community.core.devices.services.device_filesystem import DeviceFileSystem
from agentclaw.community.core.resources.services.resource_service import ResourceService


@pytest.mark.parametrize(
    "metadata, bot, expected",
    [
        ({"entity_id": "upload"}, {"entity_id": "team"}, "upload"),
        (None, {"entity_id": "team", "owner_id": "owner"}, "team"),
        ({}, {"owner_id": "owner"}, "owner"),
        (None, None, "creator"),
        (None, {}, None),
    ],
)
def test_non_default_workspace_precedence(tmp_path, metadata, bot, expected):
    repo = Mock()
    repo.get_by_id.return_value = {
        "name": "Guide",
        "resource_type": "url",
        "bolt_id": "bot",
        "user_id": "creator",
        "metadata": metadata,
    }
    bots = Mock()
    bots.get_by_id.return_value = bot
    for entity in ("upload", "team", "owner", "creator"):
        service = ResourceService(
            repository=repo,
            path_factory=Mock(),
            data_dir=tmp_path,
            bot_repo=bots,
            bot_id="bot",
            entity_id=entity,
        )
        assert (service.get_resource("1") is not None) == (entity == expected)
    if metadata:
        bots.get_by_id.assert_not_called()
    else:
        bots.get_by_id.assert_called_with("bot")


@pytest.mark.asyncio
@pytest.mark.parametrize("is_directory", [False, True], ids=["file", "directory"])
async def test_baas_resource_delete_uses_matching_operation(tmp_path, is_directory):
    repo = Mock()
    repo.get_by_id.return_value = {
        "name": "Guide",
        "resource_type": "file",
        "attributes": {"path": "/docs/guide", "is_directory": is_directory},
        "metadata": {
            "entity_id": "staff_owner",
            "bot_id": "bot",
            "engine_type": "openclaw",
        },
    }
    repo.delete.return_value = True
    paths = Mock()
    paths.get_bot_data_dir.return_value = tmp_path / "bot"
    service = ResourceService(repository=repo, path_factory=paths, data_dir=tmp_path)
    device_fs = Mock(spec=DeviceFileSystem)

    assert service.delete_resource("1", device_provider="baas", device_fs=device_fs)
    await asyncio.sleep(0)  # Let the scheduled device operation run.

    target = str(tmp_path / "bot/docs/guide")
    if is_directory:
        device_fs.delete_tree.assert_awaited_once_with(target)
        device_fs.delete_file.assert_not_called()
    else:
        device_fs.delete_file.assert_awaited_once_with(target)
        device_fs.delete_tree.assert_not_called()
    repo.delete.assert_called_once_with("1")
