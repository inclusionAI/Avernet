"""Bounded traversal behavior for provider-agnostic resource search."""
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
)
from agentclaw.community.core.devices.services.device_filesystem import (
    DevicePathForbiddenError,
    DevicePathIsNotDirectoryError,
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


@pytest.mark.asyncio
async def test_search_root_listing_denied_stays_fail_closed():
    """A denied root listing (``path=""``) is addressed, not incidental.

    The workspace-root search itself is the caller-supplied path, so the
    engine's 403 on listing the root must surface (fail-closed) instead of
    silently answering "no matches" — an empty result set would claim the
    whole workspace was searched.
    """
    device_fs = MagicMock()
    device_fs.list_dir = AsyncMock(
        side_effect=DevicePathForbiddenError("Listing denied by the engine: workspace")
    )

    with pytest.raises(DevicePathForbiddenError):
        await _service(device_fs).search_files(**_COORDS, keyword="target")

    device_fs.list_dir.assert_awaited_once_with("workspace")


@pytest.mark.asyncio
async def test_search_incidental_child_non_permission_error_propagates():
    """Only the classified listing-denied verdict is advisory for children.

    An incidental directory whose listing fails for any *other* reason — a bare
    ``PermissionError``, the classified not-a-directory verdict, a transient
    upstream fault (``>=500`` re-raised by the device layer as
    ``DeviceConnectionUnavailableError``), the proxy's raw 401 token rejection,
    or a transport timeout — must propagate: silently skipping it would hide
    real failures behind an empty-looking search result. Only the engine's own
    403 authorization verdict (``DevicePathForbiddenError``) is the curated
    "incidental, skip with a WARNING" case — every other failure is fail-closed.
    """

    def _upstream_status_error(status_code: int) -> httpx.HTTPStatusError:
        request = httpx.Request("POST", "http://fake/api/file/list")
        response = httpx.Response(status_code=status_code, request=request)
        return httpx.HTTPStatusError(
            f"Server error '{status_code}' for url '...'",
            request=request,
            response=response,
        )

    booms = (
        PermissionError("os-level read denied"),
        DevicePathIsNotDirectoryError("path is a file"),
        DeviceConnectionUnavailableError("upstream HTTP 500, classified"),
        _upstream_status_error(401),
        httpx.TimeoutException("read timed out"),
    )
    for boom in booms:
        device_fs = MagicMock()

        async def _list_dir(logical, _boom=boom):
            if logical == "workspace/config":
                raise _boom
            if logical == "workspace":
                return [
                    {"name": "config", "is_dir": True},
                    {"name": "target.txt", "is_dir": False},
                ]
            return []

        device_fs.list_dir = AsyncMock(side_effect=_list_dir)

        with pytest.raises(type(boom)):
            await _service(device_fs).search_files(**_COORDS, keyword="target")


@pytest.mark.asyncio
async def test_search_logs_warning_when_skipping_denied_dir(caplog):
    """Skipping an engine-denied directory is observable, not silent.

    The skip contract ("incidental denied dir, WARNING, keep the rest") only
    stays honest if the WARNING actually names the skipped directory.
    """
    device_fs = MagicMock()

    async def _list_dir(logical):
        if logical == "workspace/config":
            raise DevicePathForbiddenError("Listing denied by the engine: workspace/config")
        if logical == "workspace":
            return [
                {"name": "config", "is_dir": True},
                {"name": "target.txt", "is_dir": False},
            ]
        return []

    device_fs.list_dir = AsyncMock(side_effect=_list_dir)

    with caplog.at_level("WARNING"):
        items, truncated = await _service(device_fs).search_files(
            **_COORDS, keyword="target"
        )

    assert [item["path"] for item in items] == ["target.txt"]
    assert truncated is False
    warnings = [
        r
        for r in caplog.records
        if "skipping unlistable dir" in r.getMessage() and "path=config" in r.getMessage()
    ]
    assert warnings, "expected a WARNING naming the skipped denied directory"
