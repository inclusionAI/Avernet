"""The Manifest clear shares one device filesystem from listing to deletion."""

from unittest.mock import AsyncMock, MagicMock, call

import pytest

from agentclaw.community.core.apply_engine.materialisers.resources import ResourcesMaterialiser
from agentclaw.community.core.apply_engine.resource_files import DeviceResource
from .test_resource_file_service import _COORDS, _svc


@pytest.mark.asyncio
async def test_manifest_workspace_clear_shares_resolution_and_uses_listed_file_types():
    device_fs = MagicMock()
    device_fs.list_dir = AsyncMock(side_effect=[
        [
            {"name": "a.txt", "is_dir": False},
            {"name": "b.txt", "is_dir": False},
            {"name": "docs", "is_dir": True},
            {"name": ".protected", "is_dir": True},
        ],
        [{"name": "doc.txt", "is_dir": False}],
    ])
    device_fs.delete_file = AsyncMock(return_value=True)
    device_fs.delete_tree = AsyncMock(return_value=True)
    service, dispatcher = _svc(provider="teclaw", device_fs=device_fs)
    original_delete = service.delete
    service.delete = AsyncMock(wraps=original_delete)
    scope = MagicMock()
    service._resolve_ctx = MagicMock(return_value=scope)
    materialiser = ResourcesMaterialiser(DeviceResource(service), MagicMock(), MagicMock())

    removed = await materialiser._clear(_COORDS)

    service._resolve_ctx.assert_called_once()
    dispatcher.dispatch_addressed.assert_called_once()
    assert device_fs.list_dir.await_args_list == [
        call("workspace", recursive=False), call("workspace/docs", recursive=True),
    ]
    assert {entry.path for entry in removed} == {"a.txt", "b.txt", "docs", "docs/doc.txt"}
    assert {args.args[0] for args in device_fs.delete_file.await_args_list} == {
        "workspace/a.txt", "workspace/b.txt",
    }
    assert all(c.kwargs["is_directory"] is False for c in service.delete.await_args_list)
    assert all(c.kwargs["runtime_context"] is scope for c in service.delete.await_args_list)
    assert all(c.kwargs["device_fs"] is device_fs for c in service.delete.await_args_list)
    device_fs.delete_tree.assert_awaited_once_with("workspace/docs")
