"""Legacy resource IDs must be scoped to the authorized workspace."""

import asyncio
import threading
from typing import Annotated

import pytest

from agentclaw.community.core.bot_collaborator.services.collaborator_lock_service import (
    CollaboratorLockService,
)
from agentclaw.community.core.devices.services.device_context import DeviceNotBoundError
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.repository.protocols.platform import (
    ResourceRepositoryProtocol,
)
from agentclaw.community.core.workspace.path_factory import WorkspacePathFactory
from agentclaw.community.di.modules.skill_center_module import (
    DeviceFilesystemDispatcher,
)
from agentclaw.community.plugin_api.http_client import QUALIFIER_BAAS, HttpClient
from tests.community.factories.access import make_staff_user
from tests.community.factories.bot_collaborator import make_bot, make_collaborator
from tests.community.factories.devices import make_active_local_device
from tests.community.framework.device_seams import (
    install_fake_filesystem_dispatcher,
    install_fake_resolver,
)
from tests.community.framework.endpoint_helpers import http_envelope_response


@pytest.fixture
def resource_path(world):
    for user in ("u_owner", "u_collab", "outsider"):
        make_staff_user(world, user_id=user)
    make_bot(world, binding_id=make_active_local_device(world))
    make_bot(world, bot_id="other", owner_id="outsider")
    make_collaborator(world)
    row = world.get(ResourceRepositoryProtocol).create(
        {
            "name": "marker.txt",
            "resource_type": "file",
            "status": "active",
            "attributes": {"path": "marker.txt"},
            "metadata": {"entity_id": "u_owner"},
            "user_id": "u_owner",
            "bolt_id": "bot_test",
        }
    )
    return f"/api/resources/{row['id']}"


@pytest.mark.asyncio
@pytest.mark.parametrize("actor", ["u_owner", "u_collab"])
@pytest.mark.parametrize(
    "extra_params",
    [{"entity_id": "u_owner"}, {}],
)
async def test_read_without_edit_lock(
    world, async_client, resource_path, actor, extra_params
):
    data = world.get(WorkspacePathFactory).get_bot_data_dir("u_owner", "bot_test")
    data.mkdir(parents=True, exist_ok=True)
    (data / "marker.txt").write_bytes(b"legacy bytes")
    headers = {"x-user-id": actor}
    params = {"bot_id": "bot_test", "engine_type": "openclaw", **extra_params}
    response = await async_client.get(resource_path, headers=headers, params=params)
    assert response.status_code == 200
    assert response.json()["data"]["name"] == "marker.txt"
    download = await async_client.get(
        resource_path + "/download", headers=headers, params=params
    )
    assert download.status_code == 200
    assert download.content == b"legacy bytes"
    preview = await async_client.get(
        resource_path + "/preview", headers=headers, params=params
    )
    assert preview.status_code == 200
    assert preview.json()["data"]["content"] == "legacy bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/download", "/preview"])
@pytest.mark.parametrize(
    "locator",
    [
        {"bot_id": "bot_test", "entity_id": "u_owner"},
        {"default_bot_id": "bot_test", "entity_id": "u_owner"},
        {"bot_id": "bot_test", "entity_id": "outsider"},
        {"bot_id": "other", "entity_id": "outsider"},
        {},
    ],
)
async def test_foreign_id_hidden(async_client, resource_path, suffix, locator):
    response = await async_client.get(
        resource_path + suffix,
        headers={"x-user-id": "outsider"},
        params={**locator, "engine_type": "openclaw"},
    )
    assert response.status_code in (403, 404)
    assert "marker.txt" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["", "/download", "/preview"])
async def test_deleted_id_hidden(world, async_client, resource_path, suffix):
    world.get(ResourceRepositoryProtocol).delete(resource_path.rsplit("/", 1)[1])
    response = await async_client.get(
        resource_path + suffix,
        headers={"x-user-id": "u_owner"},
        params={
            "bot_id": "bot_test",
            "entity_id": "u_owner",
            "engine_type": "openclaw",
        },
    )
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_default_bot_rows_without_workspace_metadata_are_owner_scoped(
    world, async_client
):
    for actor in ("owner", "other"):
        make_staff_user(world, user_id=actor)
    row = world.get(ResourceRepositoryProtocol).create(
        {
            "name": "private",
            "resource_type": "url",
            "attributes": {"url": "https://example.test"},
            "user_id": "owner",
            "bolt_id": "default",
        }
    )
    for actor, extra, status in (
        ("owner", {}, 200),
        ("other", {}, 404),
        ("other", {"entity_id": "owner"}, 403),
    ):
        response = await async_client.get(
            f"/api/resources/{row['id']}",
            headers={"x-user-id": actor},
            params={"engine_type": "openclaw", **extra},
        )
        assert response.status_code == status


@pytest.mark.asyncio
async def test_deleted_link_detail_preserves_deleted_status_contract(
    world, async_client
):
    make_staff_user(world, user_id="link_owner")
    make_bot(world, bot_id="bot_link", owner_id="link_owner")
    repo = world.get(ResourceRepositoryProtocol)
    link_row = repo.create(
        {
            "name": "Avernet Link",
            "resource_type": "link",
            "status": "active",
            "attributes": {
                "url": "https://github.com/inclusionAI/Avernet",
                "link_type": "antcode",
            },
            "metadata": {"entity_id": "link_owner"},
            "user_id": "link_owner",
            "bolt_id": "bot_link",
        }
    )
    repo.delete(str(link_row["id"]))
    resp = await async_client.get(
        f"/api/resources/{link_row['id']}",
        headers={"x-user-id": "link_owner"},
        params={"bot_id": "bot_link", "engine_type": "openclaw"},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "deleted"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, payload",
    [
        ("url", {"name": "Guide", "url": "https://example.com/guide"}),
        ("node", {"name": "Dataset", "node_address": "ipfs://dataset"}),
        (
            "links",
            {"links": {"dima": [{"name": "Task", "url": "https://example.com/task"}]}},
        ),
    ],
)
@pytest.mark.parametrize("deleter", ["u_owner", "u_collab"])
async def test_collaborator_created_resource_workspace(
    world, async_client, kind, payload, deleter
):
    for user in ("u_owner", "u_collab", "outsider"):
        make_staff_user(world, user_id=user)
    make_bot(world, binding_id=make_active_local_device(world))
    make_collaborator(world)
    locks = world.get(CollaboratorLockService)
    locks.acquire_lock("bot_test", "u_owner", "u_collab")
    params = {"bot_id": "bot_test"}
    created = await async_client.post(
        f"/api/resources/{kind}",
        headers={"x-user-id": "u_collab"},
        params=params,
        json=payload,
    )
    assert created.status_code == 200, created.text
    data = created.json()["data"]
    resource_id = str((data[0] if kind == "links" else data)["id"])
    repo = world.get(ResourceRepositoryProtocol)
    row = repo.get_by_id(resource_id)
    assert row["user_id"] == "u_collab"
    assert row["bolt_id"] == "bot_test"
    assert not (row.get("metadata") or {}).get("entity_id")
    locks.release_lock("bot_test", "u_owner", "u_collab")

    path = f"/api/resources/{resource_id}"
    for actor in ("u_owner", "u_collab"):
        headers = {"x-user-id": actor}
        for extra, expected in (
            ({}, 200),
            ({"entity_id": "u_owner"}, 200),
            ({"entity_id": "outsider"}, 404),
        ):
            response = await async_client.get(
                path, headers=headers, params={**params, **extra}
            )
            assert response.status_code == expected, response.text
    denied = await async_client.get(
        path, headers={"x-user-id": "outsider"}, params=params
    )
    assert denied.status_code in (403, 404)

    denied_delete = await async_client.delete(
        path, headers={"x-user-id": "outsider"}, params={"default_bot_id": "bot_test"}
    )
    assert denied_delete.status_code in (403, 404)

    locks.acquire_lock("bot_test", "u_owner", deleter)
    mismatch = await async_client.delete(
        path, headers={"x-user-id": deleter}, params={**params, "entity_id": "outsider"}
    )
    assert mismatch.status_code == 404
    assert repo.get_by_id(resource_id)["status"] == "active"
    deleted = await async_client.delete(
        path, headers={"x-user-id": deleter}, params=params
    )
    assert deleted.status_code == 200, deleted.text
    assert repo.get_by_id(resource_id)["status"] == "deleted"


@pytest.mark.asyncio
async def test_legacy_file_delete_uses_bound_device(world, async_client, resource_path):
    world.get(CollaboratorLockService).acquire_lock("bot_test", "u_owner", "u_owner")
    response = await async_client.delete(
        resource_path,
        headers={"x-user-id": "u_owner"},
        params={"bot_id": "bot_test", "entity_id": "u_owner"},
    )
    assert response.status_code == 200, response.text
    row = world.get(ResourceRepositoryProtocol).get_by_id(
        resource_path.rsplit("/", 1)[1]
    )
    assert row["status"] == "deleted"


class _RemoteFiles:
    def __init__(self):
        self.files = {}
        self.deleted = asyncio.Event()

    async def write_file(self, path, data):
        self.files[path] = data

    async def list_dir(self, path):
        return [
            {"name": key.rsplit("/", 1)[1], "size": len(value)}
            for key, value in self.files.items()
        ]

    async def read_file_checked(self, path, *, enforce_download_limit):
        assert enforce_download_limit is True
        return self.files.get(path)

    async def delete_file(self, path):
        del self.files[path]
        self.deleted.set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "entity, owner, actor, provider, device_id",
    [
        ("u_owner", "u_owner", "u_owner", "baas", "remote"),
        ("u_owner", "u_owner", "u_collab", "baas", "remote"),
        ("orig-owner", "new-owner", "new-owner", "arca", "remote"),
        ("orig-owner", "new-owner", "new-owner", "baas", "remote"),
        ("orig-owner", "new-owner", "new-owner", "baas", None),
    ],
)
async def test_legacy_remote_file_roundtrip(
    world, async_client, entity, owner, actor, provider, device_id
):
    for user in {entity, owner, "u_collab"}:
        make_staff_user(world, user_id=user)
    binding = world.get(DeviceBindingRepository).insert_binding(
        entity_id=entity,
        entity_type="staff",
        device_id="remote",
        device_provider=provider,
        env="dev",
        device_props={"sandbox_id": "sandbox"} if provider == "arca" else {},
        status="ACTIVE",
        apply_reason="test",
        applied_by=owner,
    )
    world.get(BotRepository).insert(
        {
            "bot_id": "bot_test",
            "bot_name": "remote",
            "owner_id": owner,
            "owner_name": "owner",
            "bot_type": "service",
            "status": "ACTIVE",
            "entity_id": entity,
            "entity_type": "user",
            "creator_id": owner,
            "active_engine": "openclaw",
            "device_id": device_id,
            "binding_id": binding,
        }
    )
    if actor != owner:
        make_collaborator(world)
    loop_thread = threading.get_ident()

    calls = []

    def ws_info(path, *, params, **kwargs):
        assert threading.get_ident() != loop_thread
        calls.append((path, params["device_affinity"]))
        return http_envelope_response(
            {
                "ws_url": "ws://localhost:8890/api/openclaw/ws",
                "token": "test-token",
                "target": "remote",
                "expires_at": 0,
            }
        )

    if provider == "arca":
        # The community test DeviceService only supports local connections.
        install_fake_resolver(
            world,
            provider=provider,
            binding_id=binding,
            conn_info={"sandbox_id": "sandbox", "url": "http://test"},
            record_calls_to=calls,
        )
        target = "bot_test"
    else:
        world.get(Annotated[HttpClient, QUALIFIER_BAAS]).set_override("get", ws_info)
        target = "/api/v1/bots/remote/ws-info"

    fs = _RemoteFiles()
    install_fake_filesystem_dispatcher(
        world, fs=fs, dispatcher_cls=DeviceFilesystemDispatcher
    )
    params = {"bot_id": "bot_test", "entity_id": entity, "engine_type": "openclaw"}
    upload = await async_client.post(
        "/api/resources/file",
        headers={"x-user-id": owner},
        params=params,
        files={"files": ("marker.txt", b"remote bytes")},
    )
    assert upload.status_code == 200 and upload.json()["success"], upload.text
    path = "/api/resources/" + str(upload.json()["data"][0]["id"])
    headers = {"x-user-id": actor}
    download = await async_client.get(
        path + "/download", headers=headers, params=params
    )
    assert download.status_code == 200 and download.content == b"remote bytes"
    preview = await async_client.get(path + "/preview", headers=headers, params=params)
    assert (
        preview.status_code == 200
        and preview.json()["data"]["content"] == "remote bytes"
    )

    remote_path, content = fs.files.popitem()
    data_dir = world.get(WorkspacePathFactory).get_bot_data_dir(entity, "bot_test")
    assert remote_path == str(data_dir / "marker.txt")
    for suffix in ("/download", "/preview"):
        missing = await async_client.get(path + suffix, headers=headers, params=params)
        assert missing.status_code == 404
        location = "Arca" if provider == "arca" else "BaaS"
        assert missing.json()["detail"] == f"File not found on {location}"
    fs.files[remote_path] = content
    world.get(CollaboratorLockService).acquire_lock("bot_test", owner, actor)
    deleted = await async_client.delete(path, headers=headers, params=params)
    assert deleted.status_code == 200, deleted.text
    await asyncio.wait_for(fs.deleted.wait(), timeout=2)
    assert not fs.files
    row = world.get(ResourceRepositoryProtocol).get_by_id(path.rsplit("/", 1)[1])
    assert row["status"] == "deleted"
    assert calls == [(target, owner)] + [(target, entity)] * 5


@pytest.mark.asyncio
async def test_default_bot_delete_requires_binding(world, async_client):
    make_staff_user(world, user_id="owner")
    repo = world.get(ResourceRepositoryProtocol)
    row = repo.create(
        {
            "name": "unbound",
            "resource_type": "url",
            "status": "active",
            "attributes": {"url": "https://example.test"},
            "user_id": "owner",
            "bolt_id": "default",
        }
    )
    with pytest.raises(DeviceNotBoundError):
        await async_client.delete(
            f"/api/resources/{row['id']}",
            headers={"x-user-id": "owner"},
            params={"engine_type": "openclaw"},
        )
    assert repo.get_by_id(str(row["id"]))["status"] == "active"


@pytest.mark.asyncio
@pytest.mark.parametrize("advertised", [True, False])
async def test_remote_preview_and_download_limits(advertised):
    from fastapi import HTTPException

    from agentclaw.community.adapters.http.resources.legacy_storage import (
        read_device_file,
    )
    from agentclaw.community.core.devices.services.device_filesystem import (
        FileTooLargeError,
    )

    class LargeFile:
        async def list_dir(self, parent):
            assert parent == "data"
            return [{"name": "large", "size": 100}]

        async def read_file_checked(self, path, *, enforce_download_limit):
            assert not advertised and enforce_download_limit
            raise FileTooLargeError("device refused download")

    with pytest.raises(HTTPException) as caught:
        await read_device_file(
            LargeFile(), "data/large", "baas", max_size=10 if advertised else None
        )
    assert caught.value.status_code == 413


@pytest.mark.asyncio
async def test_preview_unavailable_listing_still_uses_checked_download():
    import httpx
    from fastapi import HTTPException

    from agentclaw.community.adapters.http.resources.legacy_storage import read_device_file
    from agentclaw.community.core.devices.services.device_context import DeviceOfflineError

    class Offline:
        async def list_dir(self, parent):
            raise httpx.ReadTimeout("listing failed")

        async def read_file_checked(self, path, *, enforce_download_limit):
            assert enforce_download_limit is True
            raise DeviceOfflineError("offline")

    with pytest.raises(HTTPException) as caught:
        await read_device_file(Offline(), "data/marker", "baas", max_size=1)
    assert caught.value.status_code == 503


@pytest.mark.asyncio
async def test_preview_typed_unavailable_listing_still_uses_checked_download():
    """A 5xx listing failure classified as DeviceConnectionUnavailableError
    is advisory, exactly like the bare transport failure above.

    The list endpoint answering a server error does not mean the read will
    fail: checked_read_file is the source of truth, so the preview must
    succeed when the device can still serve the file itself.
    """
    from agentclaw.community.adapters.http.resources.legacy_storage import read_device_file
    from agentclaw.community.core.devices.services.device_context import (
        DeviceConnectionUnavailableError,
    )

    class ListingUnavailable:
        async def list_dir(self, parent):
            raise DeviceConnectionUnavailableError("listing 5xx")

        async def read_file_checked(self, path, *, enforce_download_limit):
            assert enforce_download_limit is True
            return b"content"

    content = await read_device_file(
        ListingUnavailable(), "data/marker", "baas", max_size=10
    )
    assert content == b"content"


@pytest.mark.asyncio
async def test_preview_forbidden_listing_still_uses_checked_download():
    from agentclaw.community.adapters.http.resources.legacy_storage import read_device_file
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathForbiddenError,
    )

    class Forbidden:
        async def list_dir(self, parent):
            assert parent == "data"
            raise DevicePathForbiddenError("Listing denied by the engine: data")

        async def read_file_checked(self, path, *, enforce_download_limit):
            assert enforce_download_limit is True
            return b"denied-dir bytes"

    # The classified 403 "listing denied" verdict must stay advisory like the
    # transport and "parent is a file" branches: it swallows into the precheck
    # and the read proceeds through the checked download, instead of escaping
    # to the internal ``/api`` handler and regressing preview to HTTP 500.
    content = await read_device_file(Forbidden(), "data/marker", "baas", max_size=1)
    assert content == b"denied-dir bytes"
