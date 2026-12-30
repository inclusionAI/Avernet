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
    ``test_read_file_raises_on_401`` and
    ``test_read_file_classifies_5xx_as_typed_unavailability``.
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
async def test_read_file_classifies_5xx_as_typed_unavailability():
    """A server failure is unavailability, not absence — it must not read as None.

    Collapsing it would let a caller treat an unreachable runtime as an empty file
    and overwrite content it never managed to read. It surfaces as the typed
    ``DeviceConnectionUnavailableError`` — same raise semantics as the raw
    ``httpx.HTTPStatusError`` it replaces, so the read never reads as success,
    while the routers' existing 503/502 contracts answer it instead of a
    generic 500+ERROR crash path (observed live as a proxypass 500 on
    /api/file/read reaching the engine-config chain as a raw exception).
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_context import (
        DeviceConnectionUnavailableError,
    )
    for status in (500, 502, 503):
        err_resp = httpx.Response(
            status_code=status, content=b"boom",
            request=httpx.Request("POST", "http://fake/"),
        )
        transport = _make_transport(response=err_resp)
        fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
        with pytest.raises(DeviceConnectionUnavailableError):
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
@pytest.mark.parametrize("status_code", (401, 403))
async def test_list_dir_preserves_auth_and_server_failures(status_code: int):
    """Only a device-level 404 is absence; auth verdicts propagate raw.

    Client verdicts below 500 (401 missing proxy token, 403 upstream refusal)
    must stay raw and loud — never classified as transient unavailability,
    mirroring the read_file contract.
    """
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
@pytest.mark.parametrize("status_code", (500, 502, 503))
async def test_list_dir_classifies_upstream_5xx_as_transient_unavailability(
    status_code: int, caplog
):
    """A proxypass 5xx on /api/file/list is a transitional device state.

    Observed live during a sandbox restart window: the same instance answered
    other endpoints 200 in the same trace while /api/file/list failed 500/502,
    so the device state is unknown, not confirmed offline. The listing must
    surface as the typed DeviceConnectionUnavailableError at WARNING level —
    the raw HTTPStatusError + ERROR-grade alarm line used to flood the
    online-error pipeline on every restart.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_context import (
        DeviceConnectionUnavailableError,
    )

    response = httpx.Response(
        status_code=status_code,
        content=b"unavailable",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport(response=response)
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )

    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.list_dir("/workspace")

    # The classification replaces the old ERROR-grade alarm line, which is what
    # the online-error samples keyed on.
    assert not [
        record for record in caplog.records
        if record.levelname == "ERROR" and "list_dir" in record.getMessage()
    ]
    assert [
        record for record in caplog.records
        if record.levelname == "WARNING" and "list_dir" in record.getMessage()
    ]


def test_raise_if_unavailable_classifies_5xx_status_only():
    """The >=500 classification is status-only; only BaasNoActiveDevicesError
    is a provider-confirmed offline verdict.

    A proxy/BaaS 503 answering in the NO_ACTIVE_DEVICES shape is a
    startup-window transient per the services README — the status alone must
    never promote it to DeviceOfflineError, and a body-sniffing "fix" must
    not re-introduce that promotion. Mirrors the read_file classification
    test for the shared helper.
    """
    from agentclaw.community.core.devices.services.device_context import (
        DeviceConnectionUnavailableError,
        DeviceOfflineError,
    )
    from agentclaw.community.core.devices.services.device_read_errors import (
        raise_if_unavailable,
    )

    def _upstream_error(status, body=None):
        response = httpx.Response(
            status, json=body, request=httpx.Request("POST", "https://example.test")
        )
        return httpx.HTTPStatusError(
            f"Server error '{status}' for url 'https://example.test'",
            request=response.request,
            response=response,
        )

    with pytest.raises(DeviceConnectionUnavailableError) as exc_info:
        raise_if_unavailable(_upstream_error(503, body={"detail": {"error": "NO_DEVICES_FOUND"}}))
    assert not isinstance(exc_info.value, DeviceOfflineError)

    with pytest.raises(DeviceConnectionUnavailableError):
        raise_if_unavailable(_upstream_error(500))

    # Below 500 stays raw and loud: the helper is classification-only for
    # positively identified unavailability, so a caller verdict passes through.
    raise_if_unavailable(_upstream_error(403))
    raise_if_unavailable(_upstream_error(404))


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
