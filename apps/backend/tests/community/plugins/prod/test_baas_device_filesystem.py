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
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
        BaasDeviceFileSystem,
    )
    transport = _make_transport(response=_ok_response(content=b"hello world"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    result = await fs.read_file("/path/to/foo")
    assert result == b"hello world"
    transport.post.assert_called_once_with(
        "/api/file/read",
        json={"file_path": "/path/to/foo"},
        timeout=_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
    )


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
    for marker in (
        "BOT_NOT_FOUND",
        "NO_DEVICES_FOUND",
        "NO_ACTIVE_DEVICES",
        "MACHINE_NOT_FOUND",
    ):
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

    The transparent-proxy router answers 404 for its own routing failures — the
    full ``_PROXY_ROUTING_ERRORS`` set (``BOT_NOT_FOUND`` / ``NO_DEVICES_FOUND`` /
    ``NO_ACTIVE_DEVICES`` / ``MACHINE_NOT_FOUND``) — so any other 404, whatever
    its body looks like, travelled through it from the device.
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
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        BaasDeviceFileSystem,
        _TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )
    transport = _make_transport()
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    transport.post.assert_called_once_with(
        "/api/file/rmtree",
        json={"target_path": "/dir"},
        timeout=_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )


@pytest.mark.asyncio
async def test_delete_file_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        BaasDeviceFileSystem,
        _TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )
    transport = _make_transport()
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo.txt") is True
    transport.post.assert_called_once_with(
        "/api/file/remove",
        json={"target_path": "/foo.txt"},
        timeout=_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )


@pytest.mark.asyncio
async def test_list_dir_calls_transport_post():
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
        BaasDeviceFileSystem,
    )
    transport = _make_transport(
        response=_ok_response(json_body={"data": {"files": [{"name": "a"}]}})
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    files = await fs.list_dir("/dir", recursive=True)
    assert files == [{"name": "a"}]
    transport.post.assert_called_once_with(
        "/api/file/list",
        json={"dir_path": "/dir", "recursive": True},
        timeout=_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
    )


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

    for marker in (
        "BOT_NOT_FOUND",
        "NO_DEVICES_FOUND",
        "NO_ACTIVE_DEVICES",
        "MACHINE_NOT_FOUND",
    ):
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
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
        DesktopBaasDeviceFileSystem,
    )
    transport = _make_transport(response=_ok_response(content=b"x"))
    fs = DesktopBaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    await fs.read_file("/foo")
    transport.post.assert_called_once_with(
        "/api/file/read", json={"file_path": "/foo"},
        timeout=_TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
    )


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
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS as _t,
    )
    assert transport.post.call_args_list == [
        call(
            "/api/file/read",
            json={"file_path": "/workspace/install_coship_tools.py"},
            timeout=_t,
        ),
        call(
            "/api/file/list",
            json={"dir_path": "/workspace/install_coship_tools.py", "recursive": False},
            timeout=_t,
        ),
        call(
            "/api/file/read",
            json={"file_path": "/workspace/install_coship_tools.py"},
            timeout=_t,
        ),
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


# --- transient transport-timeout retry + checked listing (device list_dir family) ---

def _read_timeout() -> httpx.ReadTimeout:
    """A transport-level read timeout as the corp tracer sanitizer shapes it."""
    return httpx.ReadTimeout("HTTP transport failure")


@pytest.fixture
def no_retry_backoff(monkeypatch):
    """Drive the production retry constants, never a test-local twin."""
    from agentclaw.community.core.devices.services import baas_device_filesystem as mod

    monkeypatch.setattr(mod, "_TRANSIENT_READ_RETRY_BACKOFF_SECONDS", 0.0)


@pytest.mark.asyncio
async def test_list_dir_retries_once_on_transient_read_timeout(no_retry_backoff):
    """An isolated device-plane stall shorter than the doubled budget heals."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
        BaasDeviceFileSystem,
    )

    ok = _ok_response(json_body={"data": {"files": [{"name": "a", "is_dir": False}]}})
    transport = _make_transport(side_effect=[_read_timeout(), ok])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    listed = await fs.list_dir("/ws")

    assert listed and listed[0]["name"] == "a"
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_list_dir_timeout_exhaustion_reraises_last_attempt(no_retry_backoff):
    """Exhausted retries re-raise the last timeout's exception, exactly once retried.

    Two distinct instances make the last-attempt semantics unambiguous: the caller
    sees the same type and sanitized message, never a synthesized wrapper.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
        BaasDeviceFileSystem,
    )

    first, second = _read_timeout(), _read_timeout()
    transport = _make_transport(side_effect=[first, second])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.ReadTimeout, match="^HTTP transport failure$") as raised:
        await fs.list_dir("/ws")

    assert raised.value is second
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_read_file_retries_once_on_transient_read_timeout(no_retry_backoff):
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
        BaasDeviceFileSystem,
    )

    ok = _ok_response(content=b"payload")
    transport = _make_transport(side_effect=[_read_timeout(), ok])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    assert await fs.read_file("/ws/a.txt") == b"payload"
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_read_file_retries_once_on_connect_timeout(no_retry_backoff):
    """The retry trigger is httpx.TimeoutException as a whole, not a single subclass."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
        BaasDeviceFileSystem,
    )

    ok = _ok_response(content=b"payload")
    transport = _make_transport(
        side_effect=[httpx.ConnectTimeout("HTTP transport failure"), ok]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    assert await fs.read_file("/ws/a.txt") == b"payload"
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_list_dir_status_verdicts_never_retried():
    """An HTTPStatusError is the device answering: re-asking would re-run a verdict.

    Non-timeout transport errors (connect reset, protocol errors) are equally NOT
    retried — a stalled-but-alive path is exactly what the timeout class covers.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    response = httpx.Response(
        status_code=403, content=b"forbidden",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = _make_transport(response=response)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.HTTPStatusError):
        await fs.list_dir("/ws")
    assert transport.post.call_count == 1

    reset = httpx.RemoteProtocolError("server disconnected")
    transport2 = _make_transport(side_effect=reset)
    fs2 = BaasDeviceFileSystem(transport=transport2, conn_info=_conn_info(), path_mapper=lambda p: p)
    with pytest.raises(httpx.RemoteProtocolError):
        await fs2.list_dir("/ws")
    assert transport2.post.call_count == 1


@pytest.mark.asyncio
async def test_retry_applies_mapper_exactly_once(no_retry_backoff):
    """The retry wraps only the transport call, never the mapper line above it."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
    )

    def mapping(path: str) -> str:
        if path.startswith("identity/"):
            return "/devices/staff_x/openclaw/workspace/" + path.split("/", 1)[1]
        raise AssertionError(f"mapper saw an already-mapped path: {path}")

    ok = _ok_response(content=b"x")
    transport = _make_transport(side_effect=[_read_timeout(), ok])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=mapping)

    await fs.read_file("identity/IDENTITY.md")

    calls = transport.post.call_args_list
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
    )
    for call in calls:
        assert call.args == ("/api/file/read",)
        assert call.kwargs == {
            "json": {"file_path": "/devices/staff_x/openclaw/workspace/IDENTITY.md"},
            "timeout": _TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS,
        }


@pytest.mark.asyncio
async def test_write_file_not_retried_but_idempotent_deletes_retry_once(no_retry_backoff):
    """Writes stay one-shot; idempotent deletes get exactly one transient retry.

    A write is not idempotent so a timeout after the device acted must not be
    replayed (write_file is one transport.post_multipart). ``/api/file/remove``
    and ``/api/file/rmtree`` ARE idempotent — a transient transport timeout
    says nothing about whether the target is gone — so each delete retries once
    and then fails closed to the historical ``False``.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _REMOVE_MAX_ATTEMPTS,
        BaasDeviceFileSystem,
    )

    transport = _make_transport(side_effect=_read_timeout())
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.ReadTimeout):
        await fs.write_file("/ws/a.txt", b"x")
    assert transport.post_multipart.call_count == 1

    assert await fs.delete_file("/ws/a.txt") is False
    assert await fs.delete_tree("/ws") is False
    # one remove + one rmtree, each retried once on a transient transport timeout
    assert transport.post.call_count == 2 * _REMOVE_MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_exists_propagates_exhausted_read_timeout(no_retry_backoff):
    """exists() has no absorbing handler for a read timeout: it propagates, bounded."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
    )

    transport = _make_transport(side_effect=[_read_timeout(), _read_timeout()])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.ReadTimeout, match="^HTTP transport failure$"):
        await fs.exists("/ws/a.txt")
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_list_dir_checked_classifies_transport_failure(no_retry_backoff):
    """The checked seam turns an exhausted timeout into classified unavailability."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_context import (
        DeviceConnectionUnavailableError,
    )

    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        _TRANSIENT_READ_ATTEMPTS,
    )

    transport = _make_transport(side_effect=[_read_timeout(), _read_timeout()])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.list_dir_checked("/ws")
    assert transport.post.call_count == _TRANSIENT_READ_ATTEMPTS


@pytest.mark.asyncio
async def test_list_dir_checked_preserves_status_verdicts():
    """Classified answers keep their meaning: 404 stays absence, 400 stays a verdict."""
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathIsNotDirectoryError,
    )

    not_found = httpx.Response(
        status_code=404, content=b"nope",
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    fs = BaasDeviceFileSystem(
        transport=_make_transport(response=not_found), conn_info=_conn_info(),
        path_mapper=lambda p: p,
    )
    assert await fs.list_dir_checked("/missing") is None

    not_a_dir = httpx.Response(
        status_code=400, json={"detail": "NotADirectoryError"},
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    fs2 = BaasDeviceFileSystem(
        transport=_make_transport(response=not_a_dir), conn_info=_conn_info(),
        path_mapper=lambda p: p,
    )
    with pytest.raises(DevicePathIsNotDirectoryError):
        await fs2.list_dir_checked("/some/file.txt")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker",
    ["NO_DEVICES_FOUND", "NO_ACTIVE_DEVICES", "MACHINE_NOT_FOUND"],
)
async def test_list_dir_checked_maps_proxy_routing_404_to_offline(marker):
    """A transparent-proxy *device-unavailability* 404 is the device gone, not
    an absent directory — the checked seam upgrades it to
    :class:`DeviceOfflineError` for the capable caller.

    ``list_dir`` itself already re-raised every proxy-routing 404 (it cannot
    tell absence from "device gone"), but the checked seam previously only
    mapped ``NO_DEVICES_FOUND`` to ``DeviceOfflineError``, leaking
    ``NO_ACTIVE_DEVICES`` / ``MACHINE_NOT_FOUND`` — which secbaas'
    ``invoke-http`` router raises as 404 *before* the request reaches the
    device — as bare 404s. All three device-unavailability markers now share
    the envelope's 502/503 offline semantics. ``BOT_NOT_FOUND`` is covered
    separately (see :func:`test_list_dir_checked_keeps_bot_not_found_bare`):
    the bot itself being gone is not the device being offline.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
    from agentclaw.community.core.devices.services.baas_invoke_transport import (
        DesktopBaasInvokeTransport,
    )

    gone = httpx.Response(
        status_code=404,
        json={"detail": {"error": marker, "message": "gone", "bot_uuid": "b1"}},
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = DesktopBaasInvokeTransport(
        baas_base_url="http://baas", tenant="t", bot_uuid="BOT-x",
        engine_port=20003, headers={}, client=MagicMock(),
    )
    transport.post = MagicMock(return_value=gone)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(DeviceOfflineError):
        await fs.list_dir_checked("/ws")


@pytest.mark.asyncio
async def test_list_dir_checked_keeps_bot_not_found_bare():
    """``BOT_NOT_FOUND`` is the bot itself missing — a binding-level 404, not a
    device that is offline — so the checked seam keeps raising it bare as
    ``httpx.HTTPStatusError`` instead of papering it over as unavailability.

    Mirrors the ``test_desktop_proxy_classifies_only_explicit_missing_device``
    contract: a missing bot (404) and an offline device (502/503) answer
    different things and must stay distinguishable at this seam.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.baas_invoke_transport import (
        DesktopBaasInvokeTransport,
    )

    gone = httpx.Response(
        status_code=404,
        json={"detail": {"error": "BOT_NOT_FOUND", "message": "gone", "bot_uuid": "b1"}},
        request=httpx.Request("POST", "http://fake/api/file/list"),
    )
    transport = DesktopBaasInvokeTransport(
        baas_base_url="http://baas", tenant="t", bot_uuid="BOT-x",
        engine_port=20003, headers={}, client=MagicMock(),
    )
    transport.post = MagicMock(return_value=gone)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.HTTPStatusError) as error:
        await fs.list_dir_checked("/ws")
    assert error.value.response.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "marker",
    ["NO_DEVICES_FOUND", "NO_ACTIVE_DEVICES", "MACHINE_NOT_FOUND"],
)
async def test_read_file_checked_maps_proxy_routing_404_to_offline(marker):
    """The checked read seam mirrors the checked list seam: a device-
    unavailability routing 404 reaching it is the device gone, not the file
    missing, so ``NO_DEVICES_FOUND`` and the ``NO_ACTIVE_DEVICES`` /
    ``MACHINE_NOT_FOUND`` router 404s map to ``DeviceOfflineError`` instead of
    leaking the new markers as bare 404s. ``BOT_NOT_FOUND`` is covered
    separately by :func:`test_read_file_checked_keeps_bot_not_found_bare`.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
    from agentclaw.community.core.devices.services.baas_invoke_transport import (
        DesktopBaasInvokeTransport,
    )

    gone = httpx.Response(
        status_code=404,
        json={"detail": {"error": marker, "message": "gone", "bot_uuid": "b1"}},
        request=httpx.Request("POST", "http://fake/api/file/read"),
    )
    transport = DesktopBaasInvokeTransport(
        baas_base_url="http://baas", tenant="t", bot_uuid="BOT-x",
        engine_port=20003, headers={}, client=MagicMock(),
    )
    transport.post = MagicMock(return_value=gone)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(DeviceOfflineError):
        await fs.read_file_checked("/ws/f.txt")


@pytest.mark.asyncio
async def test_read_file_checked_keeps_bot_not_found_bare():
    """``BOT_NOT_FOUND`` at the checked read seam stays a bare
    ``httpx.HTTPStatusError`` (the bot is gone, not the device) — see
    :func:`test_list_dir_checked_keeps_bot_not_found_bare`.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    from agentclaw.community.core.devices.services.baas_invoke_transport import (
        DesktopBaasInvokeTransport,
    )

    gone = httpx.Response(
        status_code=404,
        json={"detail": {"error": "BOT_NOT_FOUND", "message": "gone", "bot_uuid": "b1"}},
        request=httpx.Request("POST", "http://fake/api/file/read"),
    )
    transport = DesktopBaasInvokeTransport(
        baas_base_url="http://baas", tenant="t", bot_uuid="BOT-x",
        engine_port=20003, headers={}, client=MagicMock(),
    )
    transport.post = MagicMock(return_value=gone)
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.HTTPStatusError) as error:
        await fs.read_file_checked("/ws/f.txt")
    assert error.value.response.status_code == 404


# --- budget-aware retry timing: attempts stay south of the ~60 s gateway cut ---

_GATEWAY_CUT_SECONDS = 60.0


@pytest.mark.asyncio
async def test_transient_retry_budget_stays_below_gateway_cut(no_retry_backoff):
    """Attempt 1 + jittered backoff + attempt 2 must fit under the ~60 s cut.

    The gateway in front of these routes severs connections at ~60 s
    (``directory_download_guards`` documents the same cut for downloads), so a
    2 × 30 s default-timeout retry — 60.5 s worst case — returned a dangling
    connection instead of the classified 502/503. The constants themselves are
    asserted, not a test-local twin, so shrinking the margin trips this test.
    """
    from agentclaw.community.core.devices.services import baas_device_filesystem as mod

    worst_case = (
        mod._TRANSIENT_READ_ATTEMPTS * mod._TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS
        + mod._TRANSIENT_READ_RETRY_BACKOFF_SECONDS * 1.5  # jitter ceiling (×U[0.5,1.5))
    )
    assert worst_case < _GATEWAY_CUT_SECONDS
    # And the budget reaches the transport: every attempt is capped.
    transport = _make_transport(side_effect=[_read_timeout(), _read_timeout()])
    fs = mod.BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )
    with pytest.raises(httpx.ReadTimeout):
        await fs.list_dir("/ws")
    for call in transport.post.call_args_list:
        assert call.kwargs.get("timeout") == mod._TRANSIENT_READ_ATTEMPT_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_delete_retry_budget_stays_below_gateway_cut():
    """The idempotent-delete retry must fit under the ~60 s gateway cut too.

    The delete path calls the same gateway, so two default-timeout attempts
    (2 × 30 s + 1.0 s backoff = 61 s worst case) would hand a slow delete back
    to a gateway hangup before the caller ever saw the classified ``False`` —
    the symmetric of the read bug the read budget test pins. The constants
    themselves are asserted (not a test-local twin), so shrinking the margin
    trips this test. No backoff patch: the real 1.0 s constant is part of the
    budget and is the single brief sleep this test pays.
    """
    from agentclaw.community.core.devices.services import baas_device_filesystem as mod

    worst_case = (
        mod._REMOVE_MAX_ATTEMPTS * mod._TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS
        + mod._REMOVE_RETRY_BACKOFF_SECONDS  # fixed (non-jittered) backoff
    )
    assert worst_case < _GATEWAY_CUT_SECONDS
    # And the budget reaches the transport: every attempt is capped.
    transport = _make_transport(side_effect=[_status_response(500), _status_response(500)])
    fs = mod.BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == mod._REMOVE_MAX_ATTEMPTS
    for post_call in transport.post.call_args_list:
        assert post_call.kwargs.get("timeout") == mod._TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_retry_backoff_is_jittered_not_lockstep(monkeypatch):
    """Same-burst retries must not realign on one fixed delay.

    The observed stalls cluster across unrelated bots in the same second; a
    fixed backoff would send every timed-out request back to the stalled proxy
    at the same instant. Two different jitter draws (stubbed ``random.random``)
    must produce two different sleeps, both inside the jittered band — proving
    both the multiplication and the U[0.5, 1.5) factor.
    """
    import asyncio as _asyncio

    from agentclaw.community.core.devices.services import baas_device_filesystem as mod

    recorded_sleeps: list[float] = []

    async def record_sleep(seconds: float):
        recorded_sleeps.append(seconds)

    draws = iter([0.0, 0.9])
    monkeypatch.setattr(_asyncio, "sleep", record_sleep)
    monkeypatch.setattr(
        mod.random, "random", lambda: next(draws)
    )
    transport = _make_transport(side_effect=[_read_timeout(), _read_timeout()] * 2)
    fs = mod.BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p
    )
    for _ in range(2):
        with pytest.raises(httpx.ReadTimeout):
            await fs.list_dir("/ws")

    base = mod._TRANSIENT_READ_RETRY_BACKOFF_SECONDS
    assert recorded_sleeps == [base * 0.5, base * 1.4]
    assert recorded_sleeps[0] != recorded_sleeps[1]
    for sleep in recorded_sleeps:
        assert base * 0.5 <= sleep < base * 1.5


@pytest.mark.asyncio
async def test_list_dir_logs_classified_transient_as_warning_not_error(
    no_retry_backoff, caplog,
):
    """Exhausted transient timeouts are classified blips: WARNING, not ERROR.

    The online-error signature this bug series closes on is the
    ``[BaasDeviceFileSystem.list_dir] error:`` ERROR log — once the checked
    seam classifies the failure into DeviceConnectionUnavailableError → 502/503,
    re-emitting it at ERROR grade keeps alarm-grade noise alive for a bounded
    blip. ``caplog`` pins the actual levels emitted.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    transport = _make_transport(side_effect=[_read_timeout(), _read_timeout()])
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(httpx.ReadTimeout):
        await fs.list_dir("/ws")

    error_records = [
        r for r in caplog.records
        if r.levelname == "ERROR" and "list_dir] error:" in r.getMessage()
    ]
    transient_records = [
        r for r in caplog.records if r.levelname == "WARNING"
    ]
    assert error_records == []
    assert any("transient transport failure" in r.getMessage() for r in transient_records)


@pytest.mark.asyncio
async def test_list_dir_keeps_error_grade_for_unclassified_failures(caplog):
    """Negative counterexample: what raise_if_unavailable does NOT own stays ERROR.

    A programming error (or hard unexpected exception) reaching ``list_dir``
    must keep the ERROR + stacktrace the fail-closed contract demands — the
    WARNING downgrade is reserved for the transient transport class the
    classifier actually owns, and must not become a blanket silence.
    """
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem

    transport = _make_transport(side_effect=ValueError("not a transport error"))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)

    with pytest.raises(ValueError):
        await fs.list_dir("/ws")

    assert any(
        r.levelname == "ERROR" and "list_dir] error:" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_checked_list_dir_helper_prefer_capability_and_leaves_legacy():
    """checked_list_dir routes capable impls to the checked seam, legacy stays as-is."""
    from agentclaw.community.core.devices.services.device_filesystem import checked_list_dir

    from unittest.mock import AsyncMock

    capable = MagicMock()
    capable.list_dir_checked = AsyncMock(return_value=[{"name": "a", "is_dir": False}])
    assert await checked_list_dir(capable, "/ws") == [{"name": "a", "is_dir": False}]
    capable.list_dir_checked.assert_awaited_once_with("/ws", recursive=False)

    legacy = MagicMock(spec=["list_dir"])
    legacy.list_dir = AsyncMock(return_value=None)
    assert await checked_list_dir(legacy, "/ws") is None
    assert not hasattr(legacy, "list_dir_checked")

    with pytest.raises(RuntimeError):
        await checked_list_dir(object(), "/ws")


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
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        BaasDeviceFileSystem,
        _TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )
    transport = _make_transport(
        side_effect=[_status_response(500), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2
    transport.post.assert_called_with(
        "/api/file/rmtree",
        json={"target_path": "/dir"},
        timeout=_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )


@pytest.mark.asyncio
async def test_delete_file_retries_once_on_transient_500_and_succeeds(monkeypatch):
    """AC1 sibling: the same bounded retry covers the single-file remove."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import (
        BaasDeviceFileSystem,
        _TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )
    transport = _make_transport(
        side_effect=[_status_response(500), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/foo.txt") is True
    assert transport.post.call_count == 2
    transport.post.assert_called_with(
        "/api/file/remove",
        json={"target_path": "/foo.txt"},
        timeout=_TRANSIENT_REMOVE_ATTEMPT_TIMEOUT_SECONDS,
    )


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
    # Pin the final-failure ERROR line byte-for-byte, not just its prefix. The
    # online-error patrol keys on the exact rendered
    # ``[BaasDeviceFileSystem.delete_tree] error: <e>`` shape, so a future
    # refactor that alters the helper's logging — a renamed class/op, a
    # reworded ``error:`` prefix, or an appended suffix — must fail here and not
    # slip past a permissive ``startswith``. The expected tail is derived from
    # the same deterministic 500 response the transport returns, so it tracks
    # the installed httpx's ``HTTPStatusError`` rendering in lockstep with what
    # the helper logs (no hard-coded prose that drifts with the httpx version).
    try:
        _status_response(500).raise_for_status()
    except httpx.HTTPStatusError as _expected:
        _expected_message = (
            "[BaasDeviceFileSystem.delete_tree] error: " + str(_expected)
        )
    assert _expected_message in error_messages, (error_messages, _expected_message)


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
    """AC5: transient then the device's own not-found verdict — goal met → True.

    The device file router maps a missing target to
    ``HTTPException(404, detail=str(FileNotFoundError))`` — a detail string that
    names the path (``engine/community/api/file/router.py`` ``_map_fs_error``).
    After a transient first attempt, only that explicit named-path verdict
    proves the delete's goal met; judgment is positive and fail-closed,
    mirroring teclaw's ``_engine_names_the_missing_path``.
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: \'/dir\'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_retry_device_404_means_goal_met(monkeypatch):
    """AC5 for ``delete_file``: transient then the device's own not-found verdict → True."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: \'/f\'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/f") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_device_404_names_mounted_target_means_goal_met(monkeypatch):
    """The engine runs ``rmtree`` on its mounted view of ``target_path`` (openclaw
    ``_convert_path`` rewrites the address onto ``/home/admin/.openclaw/...``), so a
    legitimate missing-target 404 names that mounted address — ``target_path`` as
    a path suffix after a ``/``, not verbatim. The verdict must still read it as
    goal met: fail-closed here would turn a real already-absent into ``False`` and
    let a borderline acceptance-coverage line slip (the earlier whole-token tightening
    that rejected a leading ``/`` regressed the bot-lifecycle coverage gate for exactly
    this reason). Relative-suffix matching keeps the legitimate ``True``.

    Scope: this pins the *passthrough / desktop* transport form, where the
    backend sends the logical ``/workspace/<rel>`` namespace and the engine
    mounts it under ``/home/admin/.openclaw/...`` (so the sent ``target_path``
    survives as a path-suffix of the 404 detail). It is NOT representative of
    production baas/OSS-view callers — see
    ``test_delete_*_retry_device_404_oss_host_target_stays_fail_closed`` for
    those (the engine rewrites their host ``target_path`` so the positive
    verdict correctly stays fail-closed there).
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: '
                b"'/home/admin/.openclaw/workspace/skills/bot1'"
                b'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/workspace/skills/bot1") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_retry_device_404_names_mounted_target_means_goal_met(monkeypatch):
    """``delete_file`` honours the same mounted-path relative-suffix match.

    Same passthrough / desktop transport form as the ``delete_tree`` variant
    above: the logical ``/workspace/<rel>`` the backend sent survives the
    engine's mount rewrite and is named in the 404 detail, so the verdict
    reads it as goal met. The production baas/OSS-view form is pinned by the
    fail-closed companion test below.
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: '
                b"'/home/admin/.openclaw/workspace/skills/bot1/manifest.json'"
                b'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/workspace/skills/bot1/manifest.json") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_device_404_oss_host_target_stays_fail_closed(monkeypatch):
    """Production baas/OSS-view form of the retry-404 verdict.

    ``build_workspace_mapper`` turns the logical ``workspace/<rel>`` into the
    per-bot OSS host path the backend sends the device
    (``/aidesktop/aidesktop_<env>/bolt_data/.../openclaw/workspace/<rel>``); the
    engine then folds that address through ``_convert_path`` onto its mounted
    view (``/home/admin/.openclaw/workspace/<rel>``) before running ``rmtree``,
    so a missing-target 404 names the *mounted* path. That mounted text does NOT
    contain the sent OSS-prefix ``target_path`` as a path-suffix, so
    ``_detail_names_target_path`` returns ``False`` and the retry-404 stays
    fail-closed — the contract forbids reading a rewritten/ambiguous 404 as
    "already deleted". The upstream may then see a false "delete failed" (DB
    record residue, no 502), but no data is lost and the bounded retry already
    absorbed the transient root cause. This pins the honest production
    behaviour the passthrough-form ``names_mounted_target`` tests must NOT be
    taken to prove (folding OSS host paths to the mounted view would be a
    separate, deliberately-scoped change).
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    # The backend sends the OSS host path the workspace mapper produced
    # (identity mapper here feeds that host path directly into ``delete_tree``).
    oss_host = (
        "/aidesktop/aidesktop_prod/bolt_data/staff_0001/default/openclaw/"
        "workspace/skills/bot1"
    )
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: '
                b"'/home/admin/.openclaw/workspace/skills/bot1'"
                b'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p,
    )
    assert await fs.delete_tree(oss_host) is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_retry_device_404_oss_host_target_stays_fail_closed(monkeypatch):
    """``delete_file`` honours the same production-form fail-closed verdict.

    Same shape as the ``delete_tree`` companion: the backend sends the OSS host
    path, the engine names the mounted rewrite in the 404 detail, the sent host
    path is not a suffix of the mounted detail, and the verdict correctly stays
    fail-closed.
    """
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    oss_host = (
        "/aidesktop/aidesktop_prod/bolt_data/staff_0001/default/openclaw/"
        "workspace/skills/bot1/manifest.json"
    )
    transport = _make_transport(
        side_effect=[
            _status_response(500),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: '
                b"'/home/admin/.openclaw/workspace/skills/bot1/manifest.json'"
                b'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(
        transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p,
    )
    assert await fs.delete_file(oss_host) is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        # recursive rmtree that hit a vanishing descendant — the request was for
        # the tree, the 404 names a CHILD, so the tree is NOT proven absent
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1/child'"
            b'"}',
            id="descendant",
        ),
        # a longer name that merely starts with the target path token
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1.bak'"
            b'"}',
            id="longer-name-bak",
        ),
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1backup'"
            b'"}',
            id="longer-name-suffix",
        ),
        # the target appears only as a substring of a longer token (no separator)
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1X'"
            b'"}',
            id="substring-prefix-of-longer-token",
        ),
        # a completely unrelated path naming a sibling directory
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot2'"
            b'"}',
            id="other-path",
        ),
    ],
)
async def test_delete_tree_retry_404_naming_non_target_fails_closed(monkeypatch, body):
    """A retry-404 whose detail names a descendant, a longer name, or some other
    path — not the very ``target_path`` this delete asked to remove — is ambiguity,
    not absence: a recursive ``rmtree`` that hit a vanishing child must NOT be read
    as the requested tree being gone (that would return ``True`` while the tree is
    still on disk and let the upstream clear DB records for files that remain). The
    verdict fails closed to ``False`` for both ``delete_tree`` and ``delete_file``."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(404, content=body)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/workspace/skills/bot1") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1/manifest.json.child'"
            b'"}',
            id="descendant",
        ),
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot1/manifest.json.bak'"
            b'"}',
            id="longer-name-bak",
        ),
        pytest.param(
            b'{"detail": "[Errno 2] No such file or directory: '
            b"'/workspace/skills/bot2/manifest.json'"
            b'"}',
            id="other-path",
        ),
    ],
)
async def test_delete_file_retry_404_naming_non_target_fails_closed(monkeypatch, body):
    """``delete_file`` honours the same target-naming fail-closed contract."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(404, content=body)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/workspace/skills/bot1/manifest.json") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_transport_failure_then_device_404_means_goal_met(monkeypatch):
    """AC4→AC5 chain: unknown-outcome transport failure, then the retry's
    device not-found verdict — the attempt before it cannot be proven landed,
    but the retry's named-path 404 is the device answering for the target."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[
            httpx.ConnectError("connection reset"),
            _status_response(
                404,
                content=b'{"detail": "[Errno 2] No such file or directory: \'/dir\'"}',
            ),
        ]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        # transparent-proxy routing failures: the bot/device is gone, not the file —
        # secbaas raises these 404s before the request reaches the device
        pytest.param(
            b'{"detail": {"error": "NO_ACTIVE_DEVICES", "message": "no active instance", "bot_uuid": "b1"}}',
            id="proxy-no-active-devices",
        ),
        pytest.param(
            b'{"detail": {"error": "MACHINE_NOT_FOUND", "message": "machine gone", "bot_uuid": "b1"}}',
            id="proxy-machine-not-found",
        ),
        pytest.param(
            b'{"detail": {"error": "BOT_NOT_FOUND", "message": "gone", "bot_uuid": "b1"}}',
            id="proxy-bot-not-found",
        ),
        # FastAPI's default route-miss body: route-level ambiguity, not a verdict
        pytest.param(b'{"detail": "Not Found"}', id="route-miss"),
        # ambiguous/empty/non-JSON bodies prove nothing and must fail closed
        pytest.param(b"not found", id="plain-text"),
        pytest.param(b"", id="empty-body"),
    ],
)
async def test_delete_tree_retry_ambiguous_404_fails_closed(monkeypatch, body):
    """A retry-404 that is not the device file router's named-path verdict
    (proxy routing error dict / route-miss generic text / ambiguous body) is
    unavailability, never proven absence — ``False`` per the fail-closed
    contract; a false ``True`` would clear DB records for files still there."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(404, content=body)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            b'{"detail": {"error": "NO_ACTIVE_DEVICES", "message": "no active instance", "bot_uuid": "b1"}}',
            id="proxy-no-active-devices",
        ),
        pytest.param(
            b'{"detail": {"error": "MACHINE_NOT_FOUND", "message": "machine gone", "bot_uuid": "b1"}}',
            id="proxy-machine-not-found",
        ),
        pytest.param(b'{"detail": "Not Found"}', id="route-miss"),
        pytest.param(b"not found", id="plain-text"),
        pytest.param(b"", id="empty-body"),
    ],
)
async def test_delete_file_retry_ambiguous_404_fails_closed(monkeypatch, body):
    """``delete_file`` honours the same positive fail-closed retry-404 split."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(500), _status_response(404, content=body)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/f") is False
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


def _structured_offline_response(status_code: int, error: str) -> httpx.Response:
    """secbaas' structured device-offline envelope: a JSON ``detail`` dict.

    Mirrors ``bot_service/http_router.py``'s ``_device_creation_http_exception``
    (502 ``MACHINE_OFFLINE`` / ``MACHINE_NOT_CONNECTED``) and the 503 facade
    handler (``DEVICE_OFFLINE``): the proxy raises this *before* the request
    reaches the device to say the device is down — a steady state, not a
    transient blip, so the delete retry must short-circuit instead of
    replaying against a device the router already says is offline.
    """
    import json as _json
    return httpx.Response(
        status_code=status_code,
        content=_json.dumps(
            {"detail": {"error": error, "message": "offline", "bot_uuid": "b1"}}
        ).encode(),
        request=httpx.Request("POST", "http://fake/"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code, error",
    [
        pytest.param(502, "MACHINE_OFFLINE", id="502-machine-offline"),
        pytest.param(502, "MACHINE_NOT_CONNECTED", id="502-machine-not-connected"),
        pytest.param(503, "DEVICE_OFFLINE", id="503-device-offline"),
    ],
)
async def test_delete_tree_short_circuits_on_structured_offline_5xx(
    monkeypatch, status_code, error
):
    """A steady structured-offline 502/503 never retries — the router says the
    device is down before the request reached it, so a replay cannot reach a
    device it already confirmed offline. Single call, ``False``."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_structured_offline_response(status_code, error))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code, error",
    [
        pytest.param(502, "MACHINE_OFFLINE", id="502-machine-offline"),
        pytest.param(503, "DEVICE_OFFLINE", id="503-device-offline"),
    ],
)
async def test_delete_file_short_circuits_on_structured_offline_5xx(
    monkeypatch, status_code, error
):
    """``delete_file`` honours the same structured-offline short-circuit."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_structured_offline_response(status_code, error))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_file("/f") is False
    assert transport.post.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [500, 502, 503, 504])
async def test_delete_tree_retries_once_on_generic_5xx_then_succeeds(
    monkeypatch, status_code
):
    """A generic (non-offline) 5xx is the transient class the live incident
    sample belongs to — clear once, the retry clears it → True, 2 calls."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(status_code), _ok_response()]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is True
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code, body",
    [
        # a 502 with no/empty body or a non-offline code stays transient and retries
        pytest.param(502, b"", id="502-empty"),
        pytest.param(503, b"", id="503-empty"),
        pytest.param(
            502,
            b'{"detail": {"error": "BAD_GATEWAY", "message": "upstream gone"}}',
            id="502-bad-gateway-not-offline-code",
        ),
    ],
)
async def test_delete_tree_retries_generic_unstructured_5xx(monkeypatch, status_code, body):
    """A 5xx that does not carry a structured-offline ``detail`` is not a
    known-steady state — it may be a transient gateway blip (the live-incident
    class), so it still earns the one bounded retry (→ False here once the
    retry also fails). 2 calls, not 1."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(
        side_effect=[_status_response(status_code, content=body), _status_response(status_code, content=body)]
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [501, 505])
async def test_delete_tree_does_not_retry_permanent_5xx(monkeypatch, status_code):
    """Permanent 5xx (``501`` capability-declined, ``505``+) is a steady
    verdict the replay cannot change — single call, ``False``. The historical
    ``>= 500`` arm would have wasted one replay on the capability refusal."""
    _no_remove_backoff(monkeypatch)
    from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
    transport = _make_transport(response=_status_response(status_code))
    fs = BaasDeviceFileSystem(transport=transport, conn_info=_conn_info(), path_mapper=lambda p: p)
    assert await fs.delete_tree("/dir") is False
    assert transport.post.call_count == 1

