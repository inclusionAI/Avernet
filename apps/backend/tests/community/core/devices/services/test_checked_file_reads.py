from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.devices.services.baas_device_filesystem import BaasDeviceFileSystem
from agentclaw.community.core.devices.services.device_context import DeviceConnectionUnavailableError, DeviceOfflineError
from agentclaw.community.core.devices.services.device_filesystem import checked_read_file
from agentclaw.community.core.devices.services.local_device_filesystem import LocalDeviceFileSystem
from agentclaw.community.core.devices.services.teclaw_device_filesystem import TeclawDeviceFileSystem
from agentclaw.community.core.service_bot.baas_service_errors import BaasNoActiveDevicesError


@pytest.mark.asyncio
@pytest.mark.parametrize('cls', [BaasDeviceFileSystem, TeclawDeviceFileSystem])
async def test_checked_read_distinguishes_offline_from_missing(cls):
    transport = MagicMock()
    fs = cls(transport=transport, conn_info={}, path_mapper=lambda p: p)
    transport.post.side_effect = BaasNoActiveDevicesError(status_code=404)
    with pytest.raises(DeviceOfflineError):
        await fs.read_file_checked('file')
    transport.post.side_effect = httpx.ConnectError('unreachable')
    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.read_file_checked('file')
    transport.post.side_effect = None
    transport.post.return_value = httpx.Response(404, request=httpx.Request('POST', 'https://example.test'))
    assert await fs.read_file_checked('file') is None


@pytest.mark.asyncio
async def test_checked_read_legacy_provider_fails_without_assuming_absence():
    class Legacy:
        async def read_file(self, path, *, enforce_download_limit=False):
            return None
    with pytest.raises(RuntimeError, match='cannot distinguish'):
        await checked_read_file(Legacy(), 'file')


@pytest.mark.asyncio
async def test_checked_read_legacy_provider_keeps_successful_reads():
    class Legacy:
        async def read_file(self, path, *, enforce_download_limit=False):
            return b'legacy'
    assert await checked_read_file(Legacy(), 'file') == b'legacy'


@pytest.mark.asyncio
async def test_checked_download_does_not_call_legacy_provider():
    class Legacy:
        async def read_file(self, path, *, enforce_download_limit=False):
            pytest.fail('legacy download cannot prove size precheck')
    with pytest.raises(RuntimeError, match='checked downloads'):
        await checked_read_file(Legacy(), 'file', enforce_download_limit=True)


@pytest.mark.asyncio
async def test_local_checked_read_preserves_absence_and_content(tmp_path):
    fs = LocalDeviceFileSystem()
    f = tmp_path / 'file'
    assert await fs.read_file_checked(str(f)) is None
    f.write_bytes(b'ok')
    assert await fs.read_file_checked(str(f)) == b'ok'


@pytest.mark.asyncio
async def test_teclaw_checked_read_does_not_turn_denial_into_unavailability():
    transport = MagicMock()
    transport.post.return_value = httpx.Response(403, request=httpx.Request('POST', 'https://example.test'))
    fs = TeclawDeviceFileSystem(transport=transport, conn_info={}, path_mapper=lambda p: p)
    assert await fs.read_file('file') is None
    with pytest.raises(httpx.HTTPStatusError) as error:
        await fs.read_file_checked('file')
    assert error.value.response.status_code == 403


def test_publish_context_propagates_offline_only_for_checked_read():
    from agentclaw.community.core.services.resource_file_service import ResourceFileService

    service = ResourceFileService.__new__(ResourceFileService)
    service._stage_bind_id = MagicMock(return_value=12)
    service._resolver = MagicMock()
    service._resolver.resolve_for_binding.side_effect = DeviceOfflineError('offline')
    with pytest.raises(DeviceOfflineError):
        service._resolve_ctx(bot_id='b', entity_id='u', publish_id='p', checked=True)
    with pytest.raises(ValueError):
        service._resolve_ctx(bot_id='b', entity_id='u', publish_id='p')


@pytest.mark.asyncio
@pytest.mark.parametrize('code, expected', [('NO_DEVICES_FOUND', DeviceOfflineError), ('BOT_NOT_FOUND', httpx.HTTPStatusError)])
async def test_desktop_proxy_classifies_only_explicit_missing_device(code, expected):
    from agentclaw.community.core.devices.services.baas_invoke_transport import DesktopBaasInvokeTransport

    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(404, json={'detail': {'error': code}}, request=request)))
    transport = DesktopBaasInvokeTransport(baas_base_url='http://baas.test', tenant='test', bot_uuid='bot', engine_port=1, headers={}, client=client)
    fs = BaasDeviceFileSystem(transport=transport, conn_info={}, path_mapper=lambda path: path)
    with pytest.raises(expected):
        await fs.read_file_checked('file')
    client.close()


def _upstream_error(status, body=None):
    response = httpx.Response(
        status, json=body, request=httpx.Request('POST', 'https://example.test')
    )
    return httpx.HTTPStatusError(
        f"Server error '{status}' for url 'https://example.test'", request=response.request, response=response
    )


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [500, 502, 503])
async def test_baas_read_classifies_upstream_5xx_as_transient_unavailability(status):
    """Live shape: the transparent proxypass answers /api/file/read with a 500
    while the sandbox instance is in a restart transitional window, so the read
    blows up as a raw HTTPStatusError through the engine-config chain into a
    generic 500+ERROR. The device state is unknown, not provider-confirmed
    offline, so the read must surface as the typed transient-unavailability
    error the routers already contract to 503/WARNING (console) and enveloped
    502 (public)."""
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        status, request=httpx.Request('POST', 'https://example.test')
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info={}, path_mapper=lambda p: p)
    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.read_file('config/openclaw.json')
    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.read_file_checked('config/openclaw.json')


def test_baas_read_5xx_with_offline_shaped_body_stays_connection_unavailable():
    """The >=500 classification is status-only on purpose: only
    BaasNoActiveDevicesError carries a provider-confirmed offline verdict, and
    the services README pins a proxy/BaaS 503 (even one answering in the
    NO_ACTIVE_DEVICES shape) as a startup-window transient that must never be
    classified offline. Guards against a future body-sniffing "fix"."""
    from agentclaw.community.core.devices.services.device_read_errors import raise_if_unavailable

    with pytest.raises(DeviceConnectionUnavailableError):
        raise_if_unavailable(_upstream_error(503, body={'detail': {'error': 'NO_DEVICES_FOUND'}}))
    with pytest.raises(DeviceConnectionUnavailableError):
        raise_if_unavailable(_upstream_error(500))


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [401, 403])
async def test_baas_read_keeps_client_verdicts_raw(status):
    """A swallowed 401 once returned empty content that callers treated as
    "file gone" — statuses below 500 are caller verdicts and must stay raw and
    loud, never classified as transient unavailability."""
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        status, request=httpx.Request('POST', 'https://example.test')
    )
    fs = BaasDeviceFileSystem(transport=transport, conn_info={}, path_mapper=lambda p: p)
    with pytest.raises(httpx.HTTPStatusError) as error:
        await fs.read_file('config/openclaw.json')
    assert error.value.response.status_code == status


@pytest.mark.asyncio
async def test_checked_local_read_rejects_fifo_without_opening(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    fifo = tmp_path / 'fifo'
    os.mkfifo(fifo)
    def forbidden_read(_self):
        pytest.fail('must not open a FIFO')
    monkeypatch.setattr(Path, 'read_bytes', forbidden_read)
    assert await LocalDeviceFileSystem().read_file_checked(str(fifo)) is None


@pytest.mark.asyncio
async def test_checked_local_read_rechecks_open_file_after_replacement(tmp_path, monkeypatch):
    import os
    from agentclaw.community.core.devices.services import local_device_filesystem

    regular = tmp_path / 'regular'
    regular.write_bytes(b'ok')
    fifo = tmp_path / 'fifo'
    os.mkfifo(fifo)
    real_open = os.open
    monkeypatch.setattr(local_device_filesystem.os, 'open', lambda _path, flags: real_open(fifo, flags))
    assert await LocalDeviceFileSystem().read_file_checked(str(regular)) is None


@pytest.mark.asyncio
async def test_checked_local_read_propagates_permission_error(tmp_path, monkeypatch):
    from agentclaw.community.core.devices.services import local_device_filesystem
    def denied(_path):
        raise PermissionError('denied')
    monkeypatch.setattr(local_device_filesystem.os, 'stat', denied)
    with pytest.raises(PermissionError):
        await LocalDeviceFileSystem().read_file_checked(str(tmp_path / 'x'))


def _baas_fs_with_transport(transport):
    return BaasDeviceFileSystem(transport=transport, conn_info={}, path_mapper=lambda p: p)


@pytest.mark.asyncio
async def test_delete_tree_classifies_upstream_5xx_as_unavailable():
    """An upstream 5xx on ``/api/file/rmtree`` is the same transitional
    unavailability ``list_dir``/``read_file`` classify (PR #5791): the device
    cannot serve the delete *now*, which is a temporary connection fault, not a
    definitive refusal. So it raises ``DeviceConnectionUnavailableError``
    (→ public 502/503 "temporarily unavailable" bounded blip), NOT ``False``
    that the routes would answer as a ``[Public 502] ... Delete storage failed``
    defect sample.
    """
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        500, request=httpx.Request('POST', 'https://example.test')
    )
    fs = _baas_fs_with_transport(transport)
    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.delete_tree('/ws/skills/fp-check1228')


@pytest.mark.asyncio
async def test_delete_tree_keeps_4xx_refusal_as_false():
    """A device-semantic refusal (4xx) is not unavailability — it must stay
    ``False`` so the public routes keep their documented 502 ``Delete storage
    failed`` / 404 not-found refusal answers.
    """
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        404, request=httpx.Request('POST', 'https://example.test')
    )
    fs = _baas_fs_with_transport(transport)
    assert await fs.delete_tree('/ws/skills/fp-check1228') is False


@pytest.mark.asyncio
async def test_delete_tree_keeps_transport_timeout_false_and_unretried():
    """A transport fault (read timeout / connect error — httpx.RequestError) on
    a non-idempotent rmtree leaves the post-delete state unknown: the upstream
    never returned a positive verdict, so the mutation is fail-closed. Unlike a
    positive 5xx *response* (which is classified to ``DeviceConnectionUnavailable
    Error`` so the public routes answer a bounded 503), a silent transport fault
    stays ``False`` — preserving the existing ``delete_tree``/``delete_file`` bool
    contract that ``test_write_file_and_deletes_never_retried`` encodes and that
    every bool-shaped caller (including the fire-and-forget legacy DELETE path)
    depends on. One-shot: a transport fault is not retried.

    A boolean keeps the contract symmetric with the 4xx-refusal ``False`` and
    the generic-exception ``False`` cases already covered by
    ``test_baas_device_filesystem``; only a positive upstream 5xx is promoted.
    """
    transport = MagicMock()
    transport.post.side_effect = httpx.ReadTimeout('read timed out')
    fs = _baas_fs_with_transport(transport)
    assert await fs.delete_tree('/ws/skills/fp-check1228') is False
    assert transport.post.call_count == 1


@pytest.mark.asyncio
async def test_delete_file_classifies_upstream_5xx_as_unavailable():
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        502, request=httpx.Request('POST', 'https://example.test')
    )
    fs = _baas_fs_with_transport(transport)
    with pytest.raises(DeviceConnectionUnavailableError):
        await fs.delete_file('/ws/a.txt')


@pytest.mark.asyncio
async def test_delete_file_keeps_4xx_refusal_as_false():
    transport = MagicMock()
    transport.post.return_value = httpx.Response(
        404, request=httpx.Request('POST', 'https://example.test')
    )
    fs = _baas_fs_with_transport(transport)
    assert await fs.delete_file('/ws/a.txt') is False
