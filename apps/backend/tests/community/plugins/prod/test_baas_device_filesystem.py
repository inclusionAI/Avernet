"""BaasDeviceFileSystem / DesktopBaasDeviceFileSystem — transport-based.

8 个 file 方法走 transport.post / transport.post_multipart。write_file 是
multipart,其他都是 json POST。
"""
from unittest.mock import MagicMock, call

import httpx
import pytest

from agentclaw.community.core.devices.services.device_filesystem import FileTooLargeError


def _conn_info() -> dict:
    return {
        "bind_id": 42,
        "paas_device_id": "BOT-abc",
        "engine_port": 20003,
        "tenant": "team_claw",
    }


def _ok_response(*, json_body=None, content=None):
    if content is not None:
        return httpx.Response(
            status_code=200, content=content,
            request=httpx.Request("POST", "http://fake/"),
        )
    return httpx.Response(
        status_code=200, json=json_body or {"ok": True},
        request=httpx.Request("POST", "http://fake/"),
    )


def _make_transport(*, response=None, side_effect=None):
    t = MagicMock()
    if side_effect is not None:
        t.post.side_effect = side_effect
        t.post_multipart.side_effect = side_effect
    else:
        resp = response if response is not None else _ok_response()
        t.post.return_value = resp
        t.post_multipart.return_value = resp
    return t


@pytest.mark.asyncio
async def test_read_file_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_ok_response(content=b"hello world"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    result = await fs.read_file("/path/to/foo")
    assert result == b"hello world"
    transport.post.assert_called_once_with("/api/file/read", json={"file_path": "/path/to/foo"})


@pytest.mark.asyncio
async def test_read_file_returns_none_on_404():
    """An explicit 404 is the container saying "no such file" — the contract's ``None``.

    ``DeviceFileSystem.read_file`` documents "bytes, or None if file does not exist",
    and the two impls hitting the same read endpoint (TeclawDeviceFileSystem,
    LocalDeviceFileSystem._baas_read_file) already answer None. Raising here instead
    forced every core caller to catch httpx and made an unconfigured bot a 500.

    This is narrower than the guard it replaces, not weaker: only a *verified* 404
    becomes None, so the swallowed-401 file-loss bug stays impossible — see
    ``test_read_file_raises_on_401`` and ``test_read_file_raises_on_5xx``.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=404, content=b"not found",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.read_file("/missing") is None


@pytest.mark.asyncio
async def test_read_file_raises_on_proxy_routing_404():
    """A proxy 404 means the bot/device is gone — unavailability, not an absent file.

    ``DesktopBaasInvokeTransport`` reaches the device through secbaas'
    ``invoke-http`` router, which answers 404 with its own error body when it cannot
    route to a device — before the request reaches the device at all. Mapping that to
    ``None`` would report a gone bot as "engine config is {}", the exact
    absence/unavailability conflation the surrounding guard exists to prevent.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    for marker in ("BOT_NOT_FOUND", "NO_DEVICES_FOUND"):
        err_resp = httpx.Response(
            status_code=404,
            json={"detail": {"error": marker, "message": "gone", "bot_uuid": "b1"}},
            request=httpx.Request("POST", "http://fake/"),
        )
        transport = _make_transport(response=err_resp)
        fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
        with pytest.raises(httpx.HTTPStatusError):
            await fs.read_file("/some/file")


@pytest.mark.asyncio
async def test_read_file_returns_none_on_json_404_that_is_not_a_proxy_error():
    """Only the proxy's own markers re-raise; a device 404 with a JSON body is absence.

    The proxy emits exactly two 404s of its own, so any other 404 — whatever its body
    looks like — travelled through it from the device.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=404,
        json={"detail": "file not found"},
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.read_file("/missing") is None


@pytest.mark.asyncio
async def test_read_file_raises_on_5xx():
    """A server failure is unavailability, not absence — it must not read as None.

    Collapsing it would let a caller treat an unreachable runtime as an empty file
    and overwrite content it never managed to read.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    for status in (500, 502, 503):
        err_resp = httpx.Response(
            status_code=status, content=b"boom",
            request=httpx.Request("POST", "http://fake/"),
        )
        transport = _make_transport(response=err_resp)
        fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
        with pytest.raises(httpx.HTTPStatusError):
            await fs.read_file("/foo")


@pytest.mark.asyncio
async def test_read_file_raises_on_401():
    """The actual bug: proxypass 401 (missing x-proxypass-token) must propagate."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=401, content=b"Unauthorized",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(httpx.HTTPStatusError):
        await fs.read_file("/foo")


@pytest.mark.asyncio
async def test_write_file_calls_transport_post_multipart():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport()
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    await fs.write_file("/path/to/foo.txt", b"hello")
    transport.post_multipart.assert_called_once_with(
        "/api/file/upload",
        files={"file": ("/path/to/foo.txt", b"hello")},
        data={"target_path": "/path/to/foo.txt"},
    )


@pytest.mark.asyncio
async def test_write_file_raises_on_http_error():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=500, content=b"err",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(httpx.HTTPStatusError):
        await fs.write_file("/foo.txt", b"x")


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body", "classified"), [
    (403, b'{"detail":{"code":"filesystem_read_only"}}', True),
    (403, b'{"detail":"Forbidden"}', False),
    (403, b'invalid json', False),
    (500, b'{"detail":{"code":"filesystem_read_only"}}', False),
    (403, b'{"detail":{"code":"filesystem_read_only","extra":true}}', False),
])
async def test_write_file_classifies_only_the_explicit_read_only_verdict(status, body, classified):
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.errors import DeviceFileSystemReadOnlyError
    response = httpx.Response(status, content=body, request=httpx.Request("POST", "http://fake/"))
    fs = BaasDeviceFileSystem(transport=_make_transport(response=response), conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(DeviceFileSystemReadOnlyError if classified else httpx.HTTPStatusError):
        await fs.write_file("/foo", b"")


@pytest.mark.asyncio
async def test_delete_tree_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport()
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    transport.post.assert_called_once_with("/api/file/rmtree", json={"target_path": "/dir"})


@pytest.mark.asyncio
async def test_delete_file_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport()
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo.txt") is True
    transport.post.assert_called_once_with("/api/file/remove", json={"target_path": "/foo.txt"})


@pytest.mark.asyncio
async def test_list_dir_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        response=_ok_response(json_body={"data": {"files": [{"name": "a"}]}})
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    files = await fs.list_dir("/dir", recursive=True)
    assert files == [{"name": "a"}]
    transport.post.assert_called_once_with("/api/file/list", json={"dir_path": "/dir", "recursive": True})


@pytest.mark.asyncio
async def test_list_dir_returns_none_on_device_404():
    """A device-level 404 means the requested directory is absent."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    response = httpx.Response(
        status_code=404,
        json={"detail": "directory not found"},
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport(response=response)
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )

    assert await fs.list_dir("/missing") is None


@pytest.mark.asyncio
async def test_list_dir_raises_on_proxy_routing_404():
    """A proxy 404 still means the Bot/device cannot be reached."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    for marker in ("BOT_NOT_FOUND", "NO_DEVICES_FOUND"):
        response = httpx.Response(
            status_code=404,
            json={"detail": {"error": marker, "message": "gone"}},
            request=httpx.Request("POST", "http://fake/api/file/list"),
        )
        transport = _make_transport(response=response)
        fs = BaasDeviceFileSystem(
            transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
        )

        with pytest.raises(httpx.HTTPStatusError):
            await fs.list_dir("/missing")


@pytest.mark.asyncio
async def test_list_dir_maps_not_a_directory_400_to_precise_error(caplog):
    """The engine's list-of-file verdict (HTTP 400) is a caller mistake.

    It must surface as the domain error — not as a raw transport status plus an
    ERROR-grade alarm line, which is exactly how an admin clicking a file in the
    workspace tree used to show up as an online-error sample.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathIsNotDirectoryError,
    )

    response = httpx.Response(
        status_code=400,
        json={"detail": "路径不是目录: /home/admin/.aicoding/sessions/run_correlations"},
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport(response=response)
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )

    with pytest.raises(DevicePathIsNotDirectoryError) as error:
        await fs.list_dir("/home/admin/.aicoding/sessions/run_correlations")

    assert isinstance(error.value, NotADirectoryError)
    assert "/home/admin/.aicoding/sessions/run_correlations" in str(error.value)
    assert not [
        record for record in caplog.records
        if record.levelname == "ERROR" and "list_dir" in record.getMessage()
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", (401, 403, 500, 502, 503))
async def test_list_dir_preserves_auth_and_server_failures(status_code: int):
    """Only a device-level 404 is absence; auth and service failures propagate."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    response = httpx.Response(
        status_code=status_code,
        content=b"unavailable",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport(response=response)
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )

    with pytest.raises(httpx.HTTPStatusError) as error:
        await fs.list_dir("/missing")

    assert error.value.response.status_code == status_code


@pytest.mark.asyncio
async def test_exists_returns_true_when_read_succeeds():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_ok_response(content=b"data"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.exists("/foo") is True


def test_desktop_baas_device_filesystem_inherits_from_baas():
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        BaasDeviceFileSystem, DesktopBaasDeviceFileSystem,
    )
    assert issubclass(DesktopBaasDeviceFileSystem, BaasDeviceFileSystem)


@pytest.mark.asyncio
async def test_desktop_baas_device_filesystem_uses_same_logic():
    """Desktop 子类业务逻辑跟父类一致。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import DesktopBaasDeviceFileSystem
    transport = _make_transport(response=_ok_response(content=b"x"))
    fs = DesktopBaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    await fs.read_file("/foo")
    transport.post.assert_called_once_with("/api/file/read", json={"file_path": "/foo"})


# ── reads surface errors (no swallow); deletes stay best-effort idempotent ──────


@pytest.mark.asyncio
async def test_read_file_raises_on_generic_exception():
    """transport 抛通用 Exception → read_file 透传(不再吞成 None)。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(side_effect=RuntimeError("network down"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(RuntimeError):
        await fs.read_file("/foo")


@pytest.mark.asyncio
async def test_delete_tree_returns_false_on_generic_exception():
    """transport 抛通用 Exception → delete_tree 返 False(幂等删除,保持兜底)。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(side_effect=RuntimeError("boom"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False


@pytest.mark.asyncio
async def test_delete_file_returns_false_on_generic_exception():
    """transport 抛通用 Exception → delete_file 返 False(幂等删除,保持兜底)。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(side_effect=RuntimeError("boom"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo") is False


@pytest.mark.asyncio
async def test_list_dir_raises_on_generic_exception():
    """transport 抛通用 Exception → list_dir 透传(不再吞成 None,避免被当成空目录)。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(side_effect=RuntimeError("boom"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(RuntimeError):
        await fs.list_dir("/dir")


@pytest.mark.asyncio
async def test_exists_returns_false_on_404():
    """exists 是布尔探测:404 即「不存在」→ False(不抛)。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=404, content=b"nope",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.exists("/missing") is False


@pytest.mark.asyncio
async def test_exists_recovers_when_file_appears_before_directory_probe():
    """A concurrent upload may win between read(file) and list(file)."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    missing = httpx.Response(
        status_code=404, content=b"not found",
        request=httpx.Request("POST", "http://fake/api/file/read"),
    )
    not_a_directory = httpx.Response(
        status_code=400, content=b"not a directory",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    winner = _ok_response(content=b"concurrent upload")
    transport = _make_transport()
    transport.post.side_effect = [missing, not_a_directory, winner]
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    assert await fs.exists("/workspace/install_coship_tools.py") is True
    assert transport.post.call_args_list == [
        call("/api/file/read", json={"file_path": "/workspace/install_coship_tools.py"}),
        call(
            "/api/file/list",
            json={"dir_path": "/workspace/install_coship_tools.py", "recursive": False},
        ),
        call("/api/file/read", json={"file_path": "/workspace/install_coship_tools.py"}),
    ]


@pytest.mark.asyncio
async def test_exists_preserves_400_when_second_read_still_finds_nothing():
    """A real bad list request must not be weakened into absence."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathIsNotDirectoryError,
    )
    missing = httpx.Response(
        status_code=404, content=b"not found",
        request=httpx.Request("POST", "http://fake/api/file/read"),
    )
    bad_request = httpx.Response(
        status_code=400, content=b"bad request",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport()
    transport.post.side_effect = [missing, bad_request, missing]
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(DevicePathIsNotDirectoryError):
        await fs.exists("/workspace/bad.txt")


@pytest.mark.asyncio
async def test_exists_raises_on_401():
    """exists 仍不吞鉴权错误:401 必须透传,而不是误报「不存在」。"""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=401, content=b"Unauthorized",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(httpx.HTTPStatusError):
        await fs.exists("/foo")


# ── download size guard & device-413 mapping (CDO 2026120600121261204) ─────────
# Mirrors the TeclawDeviceFileSystem guard (Avernet PR #4802): a BaaS device
# answers a whole-file read with a single HTTP payload and refuses oversized
# ones with 413, so oversized downloads are rejected up front and a device 413
# is mapped to the domain FileTooLargeError the endpoints already translate
# (download → HTTP 413, directory walk → DirectoryTooLargeError) instead of
# surfacing as a raw httpx error, a user-facing 500 and ERROR-level CDO noise.


@pytest.mark.asyncio
async def test_download_precheck_rejects_oversized_file_without_reading():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.baas_device_filesystem import _BAAS_DOWNLOAD_SIZE_LIMIT
    listed = _ok_response(json_body={
        "data": {"files": [
            {"name": "foo.tar.gz", "is_dir": False,
             "size": _BAAS_DOWNLOAD_SIZE_LIMIT + 1},
        ]}
    })
    transport = _make_transport(response=listed)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(FileTooLargeError, match="too large for download"):
        await fs.read_file("/ws/foo.tar.gz", enforce_download_limit=True)
    # only the listing happened — no read was attempted
    transport.post.assert_called_once()
    assert transport.post.call_args[0][0] == "/api/file/list"


@pytest.mark.asyncio
async def test_download_precheck_passes_files_within_the_cap():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    listed = _ok_response(json_body={
        "data": {"files": [{"name": "foo.csv", "is_dir": False, "size": 3}]}
    })
    transport = _make_transport()
    transport.post.side_effect = [listed, _ok_response(content=b"file-bytes")]
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.read_file("/ws/foo.csv", enforce_download_limit=True) == b"file-bytes"
    assert [c[0][0] for c in transport.post.call_args_list] == [
        "/api/file/list", "/api/file/read",
    ]


@pytest.mark.asyncio
async def test_download_precheck_tolerates_a_listing_without_size():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    listed = _ok_response(json_body={
        "data": {"files": [{"name": "foo.csv", "is_dir": False}]}
    })
    transport = _make_transport()
    transport.post.side_effect = [listed, _ok_response(content=b"file-bytes")]
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.read_file("/ws/foo.csv", enforce_download_limit=True) == b"file-bytes"


@pytest.mark.asyncio
async def test_download_precheck_tolerates_a_failed_listing():
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport()
    transport.post.side_effect = [
        httpx.ConnectError("listing down"),
        _ok_response(content=b"file-bytes"),
    ]
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.read_file("/ws/foo.csv", enforce_download_limit=True) == b"file-bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize("preserve_read_errors", [False, True])
async def test_device_413_maps_to_file_too_large(preserve_read_errors):
    """A device 413 is "too large", not a server failure — one domain answer."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=413, content=b"payload too large",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(FileTooLargeError, match="HTTP 413"):
        await fs.read_file(
            "/ws/claude-traces-last24h.tar.gz",
            preserve_read_errors=preserve_read_errors,
        )


@pytest.mark.asyncio
async def test_checked_read_maps_device_413_to_file_too_large():
    """The checked download flow gets the same domain answer, not a raw httpx error."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=413, content=b"payload too large",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(FileTooLargeError, match="HTTP 413"):
        # the listing pre-check also gets the 413 and is tolerated (best-effort)
        await fs.read_file_checked("/ws/trajectories_last24h.zip", enforce_download_limit=True)


@pytest.mark.asyncio
async def test_exists_true_when_read_says_too_large():
    """HTTP 413 proves the file is there — it is only too large to read whole."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    err_resp = httpx.Response(
        status_code=413, content=b"payload too large",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.exists("/ws/claude-traces-last24h.tar.gz") is True


# ── deletes: one bounded retry for transient device failures ──────────────────
# Live incident 2026-12-24 21:22:02: POST /api/file/rmtree answered 500 once,
# the manually retried same rmtree answered 200 in ~11s. The idempotent-delete
# contract must absorb that transient server-error class instead of surfacing
# a user-visible 502 after a single attempt.


def _no_remove_backoff(monkeypatch):
    """Retry tests must not pay the real inter-attempt backoff.

    raising=False: the constant only exists once the retry lands; before that
    the new-behaviour tests are red on dev HEAD, which is exactly the
    old-red → new-green evidence this suite pins.
    """
    import agentclaw.community.core.devices.services.baas_device_filesystem as baas_device_filesystem
    monkeypatch.setattr(
        baas_device_filesystem, "_REMOVE_RETRY_BACKOFF_SECONDS", 0,
        raising=False,
    )


def _status_response(status_code, *, content=b""):
    return httpx.Response(
        status_code=status_code, content=content,
        request=httpx.Request("POST", "http://fake/"),
    )


@pytest.mark.asyncio
async def test_delete_tree_retries_once_on_transient_500_and_succeeds(monkeypatch):
    """AC1: the live production sample — 500 once, 2xx on retry → True, 2 calls."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2
    transport.post.assert_called_with("/api/file/rmtree", json={"target_path": "/dir"})


@pytest.mark.asyncio
async def test_delete_file_retries_once_on_transient_500_and_succeeds(monkeypatch):
    """AC1 sibling: the same bounded retry covers the single-file remove."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo.txt") is True
    assert transport.post.call_count == 2
    transport.post.assert_called_with("/api/file/remove", json={"target_path": "/foo.txt"})


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_delete_tree_does_not_replay_4xx_verdicts(monkeypatch, status):
    """AC2 negative: a 4xx is the device's verdict, never replayed — single call, False.

    404→False here is dev-HEAD-contingent: the in-flight
    baas-delete-404-idempotency branch maps a first-attempt device-404 to
    True; when it lands, fold its no-replay 404 branch into the same helper
    and update this case rather than treating it as a permanent contract.
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_status_response(status))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_delete_file_does_not_replay_4xx_verdicts(monkeypatch, status):
    """AC2 sibling: authorization/validation/absence verdicts stay single-shot."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_status_response(status))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo") is False
    assert transport.post.call_count == 1


@pytest.mark.asyncio
async def test_delete_tree_stops_after_two_transient_500s(monkeypatch, caplog):
    """AC3 upper bound: consecutive transients end at exactly two attempts, False.

    Also pins the final-failure ERROR key byte-shape — the online-error
    patrol keys on the
    rendered ``[BaasDeviceFileSystem.delete_tree] error: <e>`` line (the prod
    sample's exact shape), so a future refactor that changes the helper's
    logging must fail here, not online.
    """
    import logging as _logging
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(500)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    with caplog.at_level(_logging.ERROR):
        assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2
    error_messages = [r.getMessage() for r in caplog.records if r.levelno >= _logging.ERROR]
    assert any(
        message.startswith("[BaasDeviceFileSystem.delete_tree] error: ")
        for message in error_messages
    ), error_messages


@pytest.mark.asyncio
async def test_delete_tree_stops_when_retry_times_out(monkeypatch):
    """AC3: a 500 followed by a transport timeout still ends bounded, False."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), httpx.ConnectError("reset")]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retries_transport_failure_then_succeeds(monkeypatch):
    """AC4: an unknown-outcome transport failure (timeout/reset) gets one retry."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[httpx.ConnectError("connection reset"), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_transport_failure_twice_stays_false(monkeypatch):
    """AC4 exhaustion: two transport failures keep the historical False."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[httpx.ConnectError("reset"), httpx.ConnectError("reset again")]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_device_404_means_goal_met(monkeypatch):
    """AC5: transient then device-level 404 — the target is already gone → True.

    The is_proxy_routing_failure split is deliberately the file's established
    one (read_file/list_dir use it), looser than teclaw's body-naming check —
    a module-consistent choice, not an oversight.
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(404, content=b"not found")]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_proxy_routing_404_stays_false(monkeypatch):
    """AC5 fail-closed: a proxy-routing 404 is unavailability, not absence."""
    _no_remove_backoff(monkeypatch)
    import json as _json
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    proxy_resp = httpx.Response(
        status_code=404,
        content=_json.dumps(
            {"detail": {"error": "BOT_NOT_FOUND", "message": "gone", "bot_uuid": "b1"}}
        ).encode(),
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(side_effect=[_status_response(500), proxy_resp])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2
