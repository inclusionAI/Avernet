"""Bounded traversal behavior for provider-agnostic resource search."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from agentclaw.community.core.devices.services.device_filesystem import (
    DevicePathForbiddenError,
)
from agentclaw.community.core.resources.search_policy import SEARCH_MAX_ENTRIES
from agentclaw.community.core.services.resource_file_service import ResourceFileService


_COORDS = {
    "entity_type": "staff",
    "entity_id": "u1",
    "bot_id": "bot-1",
    "engine_type": "openclaw",
}


def _service(device_fs: MagicMock) -> ResourceFileService:
    context = MagicMock(provider="baas")
    resolver = MagicMock()
    resolver.resolve_for_bot.return_value = context
    dispatcher = MagicMock()
    dispatcher.dispatch_addressed.return_value = device_fs
    return ResourceFileService(
        publish_repo=MagicMock(),
        bot_repo=MagicMock(),
        resolver=resolver,
        device_fs_dispatcher=dispatcher,
    )


@pytest.mark.asyncio
async def test_search_prunes_hidden_system_trees_but_keeps_local_skills():
    device_fs = MagicMock()
    tree = {
        "workspace": [
            {"name": ".cache", "is_dir": True},
            {"name": "conf", "is_dir": True},
            {"name": "state", "is_dir": True},
            {"name": "skills", "is_dir": True},
            {"name": "visible", "is_dir": True},
        ],
        "workspace/skills": [
            {"name": "installed", "is_dir": True},
            {"name": "skills-local", "is_dir": True},
        ],
        "workspace/skills/skills-local": [
            {"name": "target.json", "is_dir": False},
        ],
        "workspace/visible": [
            {"name": "target.txt", "is_dir": False},
        ],
    }
    device_fs.list_dir = AsyncMock(side_effect=lambda logical: tree.get(logical, []))

    items, truncated = await _service(device_fs).search_files(
        **_COORDS, keyword="target"
    )

    assert {item["path"] for item in items} == {
        "skills/skills-local/target.json",
        "visible/target.txt",
    }
    assert truncated is False
    assert {call.args[0] for call in device_fs.list_dir.await_args_list} == {
        "workspace",
        "workspace/skills",
        "workspace/skills/skills-local",
        "workspace/visible",
    }


@pytest.mark.asyncio
async def test_search_stops_at_legacy_scan_budget_and_marks_truncated():
    device_fs = MagicMock()
    device_fs.list_dir = AsyncMock(return_value=[
        {"name": f"file-{index:03d}.txt", "is_dir": False}
        for index in range(SEARCH_MAX_ENTRIES + 1)
    ])

    items, truncated = await _service(device_fs).search_files(
        **_COORDS, keyword="file"
    )

    assert len(items) == SEARCH_MAX_ENTRIES
    assert truncated is True
    device_fs.list_dir.assert_awaited_once_with("workspace")


@pytest.mark.asyncio
async def test_search_skips_incidental_unlistable_dirs_and_keeps_the_rest():
    """One engine-denied directory must not kill the whole filename search.

    The walk merely *discovers* some directories (an OS-unreadable config
    directory, say); the search surface is a curated view of the workspace, so
    an incidental directory whose listing the engine refuses (HTTP 403 →
    ``DevicePathForbiddenError``) is skipped with a WARNING and the search
    keeps answering for every other directory. This exact shape — root listing
    200, one subdirectory 403, whole endpoint 502 — used to be an
    online error-monitoring sample.
    """
    device_fs = MagicMock()
    tree = {
        "workspace": [
            {"name": "bot-backup", "is_dir": True},
            {"name": "config", "is_dir": True},
            {"name": "visible", "is_dir": True},
        ],
        "workspace/bot-backup": [
            {"name": "target.md", "is_dir": False},
        ],
        "workspace/visible": [
            {"name": "target.txt", "is_dir": False},
        ],
    }

    async def _list_dir(logical):
        if logical == "workspace/config":
            raise DevicePathForbiddenError("Listing denied by the engine: workspace/config")
        return tree.get(logical, [])

    device_fs.list_dir = AsyncMock(side_effect=_list_dir)

    items, truncated = await _service(device_fs).search_files(
        **_COORDS, keyword="target"
    )

    assert {item["path"] for item in items} == {
        "bot-backup/target.md",
        "visible/target.txt",
    }
    assert truncated is False
    assert "workspace/config" in {
        call.args[0] for call in device_fs.list_dir.await_args_list
    }


@pytest.mark.asyncio
async def test_search_addressed_path_keeps_its_forbidden_verdict():
    """The caller-supplied search root is addressed, not incidental.

    A search scoped *into* a directory the engine refuses to list must keep the
    403 verdict (fail-closed) instead of silently answering "no matches":
    returning an empty result set would claim the subtree was searched.
    """
    device_fs = MagicMock()

    async def _list_dir(logical):
        if logical == "workspace/config":
            raise DevicePathForbiddenError("Listing denied by the engine: workspace/config")
        return [{"name": "target.txt", "is_dir": False}]

    device_fs.list_dir = AsyncMock(side_effect=_list_dir)

    with pytest.raises(DevicePathForbiddenError):
        await _service(device_fs).search_files(
            **_COORDS, keyword="target", path="config"
        )

    device_fs.list_dir.assert_awaited_once_with("workspace/config")
