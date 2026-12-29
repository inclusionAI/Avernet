"""Unit tests for TeclawDeviceFileSystem.

teclaw forwards every read **and write** per-file to the engine over
the cloud ``BaasInvokeTransport`` → ``BaasService.invoke_http`` (agentclawproxy
gateway, ``x-proxypass-token``):
write → ``/api/v1/file/upload`` (multipart), delete → ``/api/v1/file/remove``,
delete_tree → the same recursive-capable ``/api/v1/file/remove``, read →
``/api/v1/file/read``, list → ``/api/v1/file/list``. No OSS write and no
whole-artifact redeliver on an edit. These tests inject a stub ``path_mapper``
(its real behavior is covered in ``test_teclaw_paths``) and pin the per-file
calls and auth header. The transport is the real one over a mocked
``BaasService``, so these also pin that ``http_info`` is resolved once per engine
path rather than once per file.
"""
from unittest.mock import MagicMock

import httpx
import pytest

from agentclaw.community.core.devices.services.baas_invoke_transport import (
    BaasInvokeTransport,
)
from agentclaw.community.core.devices.services.device_filesystem_resolver import (
    DefaultDeviceFileSystemResolver,
)
from agentclaw.community.core.devices.services import teclaw_device_filesystem
from agentclaw.community.core.devices.services.teclaw_device_filesystem import (
    TeclawDeviceFileSystem,
    _TECLAW_DOWNLOAD_SIZE_LIMIT,
)
from agentclaw.community.core.devices.services.device_filesystem import FileTooLargeError

_DEVICE_PATH = (
    "/aidesktop/aidesktop_prod/bolt_data/staff_u1/bot7/teclaw/workspace/data/foo.csv"
)
_DEVICE_DIR = (
    "/aidesktop/aidesktop_prod/bolt_data/staff_u1/bot7/teclaw/workspace/skills/my-skill"
)
_ENGINE_ROOT = "/aidesktop/aidesktop_prod/bolt_data/staff_u1/bot7/teclaw"


def _map(host_path: str) -> str:
    """Stub path_mapper: strip to the engine-relative form (``/workspace/...``).
    The real mapper (``teclaw_paths.to_engine_relative``) is tested separately;
    here we only verify the plugin routes every op through the injected mapper."""
    if host_path.startswith(_ENGINE_ROOT):
        return host_path[len(_ENGINE_ROOT):]  # e.g. /workspace/data/foo.csv
    return host_path


_ENGINE_PATH = _map(_DEVICE_PATH)  # /workspace/data/foo.csv
_ENGINE_DIR = _map(_DEVICE_DIR)    # /workspace/skills/my-skill

# build_baas_conn_info_for_http output shape: carries bind_id for invoke_http.
_CONN_INFO = {
    "bind_id": 4242,
    "paas_device_id": "BOT-uuid-1",
    "engine_port": 20003,
    "tenant": "team_claw",
}


class _FakeResponse:
    def __init__(self, *, status_code=200, content=b"", json_data=None):
        self.status_code = status_code
        self.content = content
        self._json = json_data

    def json(self):
        return self._json

    def raise_for_status(self):
        if not 200 <= self.status_code < 300:
            # Carry the json body through so status-error handling can read it,
            # exactly like a real httpx error response would.
            raise httpx.HTTPStatusError(
                "err", request=httpx.Request("POST", "http://x"),
                response=httpx.Response(self.status_code, json=self._json),
            )


@pytest.fixture(autouse=True)
def _no_remove_backoff(monkeypatch):
    """Retry tests must not pay the real inter-attempt backoff."""
    # raising=False: the constant only exists once the retry lands; before
    # that this fixture must not break the whole file's collection.
    monkeypatch.setattr(
        teclaw_device_filesystem, "_REMOVE_RETRY_BACKOFF_SECONDS", 0,
        raising=False,
    )


_ENGINE_NOT_FOUND_DETAIL = (
    "[Errno 2] No such file or directory: '" + _ENGINE_DIR + "'"
)


def _fs():
    baas = MagicMock()  # BaasService (sync .get_http_info / .invoke_http)
    transport = BaasInvokeTransport(
        bind_id=_CONN_INFO["bind_id"],
        engine_port=_CONN_INFO["engine_port"],
        tenant=_CONN_INFO["tenant"],
        baas_service=baas,
    )
    fs = TeclawDeviceFileSystem(
        transport=transport, conn_info=_CONN_INFO, path_mapper=_map,
    )
    return fs, baas


@pytest.mark.asyncio
async def test_read_preserve_errors_distinguishes_transport_failure_from_absence():
    fs, baas = _fs()
    baas.invoke_http.side_effect = httpx.ConnectError("unavailable")

    assert await fs.read_file(_DEVICE_PATH) is None
    with pytest.raises(httpx.ConnectError, match="unavailable"):
        await fs.read_file(_DEVICE_PATH, preserve_read_errors=True)


# ── write (per-file upload, no OSS / no redeliver) ────────────────────
@pytest.mark.asyncio
async def test_write_file_uploads_multipart_to_engine():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse()
    await fs.write_file(_DEVICE_PATH, b"hello")
    kwargs = baas.invoke_http.call_args.kwargs
    assert kwargs["path"] == "/api/v1/file/upload"
    assert kwargs["files"] == {"file": (_ENGINE_PATH, b"hello")}
    assert kwargs["data"] == {"target_path": _ENGINE_PATH}
    assert kwargs["bind_id"] == 4242
    assert kwargs["port"] == 20003
    assert kwargs["tenant"] == "team_claw"
    # reached through the agentclawproxy /proxypass gateway
    assert kwargs["auth_header"] == "x-proxypass-token"


@pytest.mark.asyncio
async def test_write_file_raises_on_non_2xx():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=500)
    with pytest.raises(httpx.HTTPStatusError):
        await fs.write_file(_DEVICE_PATH, b"hello")


# ── delete_file (per-file remove) ─────────────────────────────────────
@pytest.mark.asyncio
async def test_delete_file_calls_remove():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse()
    ok = await fs.delete_file(_DEVICE_PATH)
    assert ok is True
    kwargs = baas.invoke_http.call_args.kwargs
    assert kwargs["path"] == "/api/v1/file/remove"
    assert kwargs["json"] == {"target_path": _ENGINE_PATH}
    assert kwargs["auth_header"] == "x-proxypass-token"
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_file_returns_false_on_error():
    # Refusals stay single-shot: a 403 is the engine refusing the delete, not
    # reporting its own failure, so it is never replayed. (A persistent 500
    # — the engine's own failure — is the retried case covered below.)
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=403)
    assert await fs.delete_file(_DEVICE_PATH) is False
    baas.invoke_http.assert_called_once()


# ── delete_file: one bounded retry for transport failures ─────────────
@pytest.mark.asyncio
async def test_delete_file_retries_once_on_transport_failure():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(),
    ]
    assert await fs.delete_file(_DEVICE_PATH) is True
    assert [c.kwargs["path"] for c in baas.invoke_http.call_args_list] == [
        "/api/v1/file/remove", "/api/v1/file/remove",
    ]
    assert [c.kwargs["json"] for c in baas.invoke_http.call_args_list] == [
        {"target_path": _ENGINE_PATH}, {"target_path": _ENGINE_PATH},
    ]


@pytest.mark.asyncio
async def test_delete_file_retry_treats_engine_not_found_as_success():
    # The first attempt timed out after having already landed on the engine;
    # the retry answers the engine's FileNotFoundError 404 — the delete's goal
    # (target gone) is met, so True.
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(
            status_code=404,
            json_data={"detail": "[Errno 2] No such file or directory: '"
                       + _ENGINE_PATH + "'"},
        ),
    ]
    assert await fs.delete_file(_DEVICE_PATH) is True
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_retry_404_generic_route_miss_stays_false():
    # A 404 whose body is FastAPI's generic route-miss answer is NOT the
    # engine's not-found verdict — fail closed instead of guessing success.
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(status_code=404, json_data={"detail": "Not Found"}),
    ]
    assert await fs.delete_file(_DEVICE_PATH) is False
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_returns_false_when_retry_also_fails():
    fs, baas = _fs()
    baas.invoke_http.side_effect = httpx.ReadTimeout("unknown outcome")
    assert await fs.delete_file(_DEVICE_PATH) is False
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_file_retries_once_on_engine_server_error():
    # A 5xx is the engine reporting that its own attempt failed — not a
    # refusal of an idempotent delete — so it shares the single bounded retry.
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(status_code=500),
        _FakeResponse(),
    ]
    assert await fs.delete_file(_DEVICE_PATH) is True
    assert [c.kwargs["path"] for c in baas.invoke_http.call_args_list] == [
        "/api/v1/file/remove", "/api/v1/file/remove",
    ]
    assert [c.kwargs["json"] for c in baas.invoke_http.call_args_list] == [
        {"target_path": _ENGINE_PATH}, {"target_path": _ENGINE_PATH},
    ]


@pytest.mark.asyncio
async def test_delete_file_returns_false_when_server_error_persists():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=500)
    assert await fs.delete_file(_DEVICE_PATH) is False
    # the retry budget is the production constant, not a restated number
    assert baas.invoke_http.call_count == teclaw_device_filesystem._REMOVE_MAX_ATTEMPTS


# ── delete_file: first-attempt engine not-found 404 is idempotent success ──
# Live incident: a workflow batch-analysis result file was removed by its
# own lifecycle while still listed; the owner's delete hit the engine's
# FileNotFoundError 404 on the FIRST attempt — no prior request of ours even
# existed. The contract counts "already absent" as delete success, so a 404
# whose body names the requested path answers True on any attempt.


@pytest.mark.asyncio
async def test_delete_file_first_attempt_engine_not_found_is_idempotent_success():
    # The engine names the very path this delete asked to remove — the target
    # is proven absent on the first attempt, so the delete's goal is met.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404,
        json_data={"detail": "[Errno 2] No such file or directory: '"
                   + _ENGINE_PATH + "'"},
    )
    assert await fs.delete_file(_DEVICE_PATH) is True
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_file_first_attempt_404_generic_route_miss_stays_false():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404, json_data={"detail": "Not Found"},
    )
    assert await fs.delete_file(_DEVICE_PATH) is False
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_file_first_attempt_404_naming_other_path_stays_false():
    # A 404 naming a DIFFERENT path is not proof THIS target is absent —
    # fail closed instead of guessing success.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404,
        json_data={"detail": "[Errno 2] No such file or directory: "
                   "'/workspace/data/some-other-file.csv'"},
    )
    assert await fs.delete_file(_DEVICE_PATH) is False
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_file_first_attempt_404_without_readable_body_stays_false():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=404)
    assert await fs.delete_file(_DEVICE_PATH) is False
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_tree_first_attempt_engine_not_found_is_idempotent_success():
    # The delete_tree contract counts an unambiguously absent directory as
    # success; the engine naming the requested tree is that unambiguous proof.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404, json_data={"detail": _ENGINE_NOT_FOUND_DETAIL},
    )
    assert await fs.delete_tree(_DEVICE_DIR) is True
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_tree_first_attempt_404_generic_route_miss_stays_false():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404, json_data={"detail": "Not Found"},
    )
    assert await fs.delete_tree(_DEVICE_DIR) is False
    baas.invoke_http.assert_called_once()


# ── path-matching boundary: a 404 must name the requested path as a whole ──
# The engine's not-found verdict only proves absence when the 404 body names the
# very path this delete asked to remove. A 404 naming a child (a vanishing
# descendant during a recursive ``delete_tree``), a longer name (a superstring),
# or a different path is ambiguity — fail closed instead of guessing success.


@pytest.mark.asyncio
async def test_delete_file_first_attempt_404_superstring_path_stays_false():
    # A 404 naming "/workspace/data/foo.csv.bak" must NOT read as proof that
    # "/workspace/data/foo.csv" is absent — the substring would match without a
    # path boundary, so the discriminator pins the boundary.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404,
        json_data={"detail": "[Errno 2] No such file or directory: '"
                   + _ENGINE_PATH + ".bak'"},
    )
    assert await fs.delete_file(_DEVICE_PATH) is False
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_tree_first_attempt_404_naming_child_path_stays_false():
    # A recursive delete_tree that 404s on a vanishing descendant names a path
    # BELOW the requested tree ("/workspace/skills/my-skill/sub/file.txt"); that
    # is not proof the whole tree is gone — a "/" must not be a trailing
    # boundary, so fail closed.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404,
        json_data={"detail": "[Errno 2] No such file or directory: '"
                   + _ENGINE_DIR + "/sub/file.txt'"},
    )
    assert await fs.delete_tree(_DEVICE_DIR) is False
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
async def test_delete_tree_first_attempt_404_naming_other_path_stays_false():
    # A 404 naming a sibling directory is not proof the requested tree is gone.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        status_code=404,
        json_data={"detail": "[Errno 2] No such file or directory: "
                   "'/workspace/skills/another-skill'"},
    )
    assert await fs.delete_tree(_DEVICE_DIR) is False
    baas.invoke_http.assert_called_once()


# ── delete_tree (one recursive-capable remove call) ──────────────────


@pytest.mark.asyncio
async def test_delete_tree_calls_remove_once_for_the_complete_directory():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse()
    ok = await fs.delete_tree(_DEVICE_DIR)
    assert ok is True
    kwargs = baas.invoke_http.call_args.kwargs
    assert kwargs["path"] == "/api/v1/file/remove"
    assert kwargs["json"] == {"target_path": _ENGINE_DIR}
    baas.invoke_http.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [302, 404])
async def test_delete_tree_returns_false_on_any_non_2xx_without_fallback(status_code):
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=status_code)
    assert await fs.delete_tree(_DEVICE_DIR) is False
    baas.invoke_http.assert_called_once()


# ── delete_tree: one bounded retry for transport failures ──────────
# Live incident (CDO 21d35af0…): a single 30s read timeout surfaced a 502 to
# the user; the same remove answered in ~8s when retried. A transport failure
# says nothing about whether the engine landed the request, so it gets exactly
# one retry; the engine's own status answers are never replayed.


@pytest.mark.asyncio
async def test_delete_tree_retries_once_on_transport_failure():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is True
    assert [c.kwargs["path"] for c in baas.invoke_http.call_args_list] == [
        "/api/v1/file/remove", "/api/v1/file/remove",
    ]
    assert [c.kwargs["json"] for c in baas.invoke_http.call_args_list] == [
        {"target_path": _ENGINE_DIR}, {"target_path": _ENGINE_DIR},
    ]


@pytest.mark.asyncio
async def test_delete_tree_retry_treats_engine_not_found_as_success():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(status_code=404, json_data={"detail": _ENGINE_NOT_FOUND_DETAIL}),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is True
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_404_generic_route_miss_stays_false():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(status_code=404, json_data={"detail": "Not Found"}),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is False
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_retry_404_without_readable_body_stays_false():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ReadTimeout("HTTP transport failure"),
        _FakeResponse(status_code=404),  # unparseable/absent body — ambiguous
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is False
    assert baas.invoke_http.call_count == 2


# ── delete_tree: the engine's own 5xx shares the bounded retry ──────
# Live incident (2026-12-29 13:00:15 production window, a manifest resources
# clear): the one-shot remove answered 500, the same remove succeeded when
# re-issued minutes later. A 5xx is the engine's own-failure report for an idempotent
# call, not a refusal — so it gets the one bounded retry, in the same budget
# as transport failures. Refusals (302/404 above) stay single-shot.


@pytest.mark.asyncio
async def test_delete_tree_retries_once_on_engine_server_error():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(status_code=500),
        _FakeResponse(),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is True
    assert [c.kwargs["path"] for c in baas.invoke_http.call_args_list] == [
        "/api/v1/file/remove", "/api/v1/file/remove",
    ]
    assert [c.kwargs["json"] for c in baas.invoke_http.call_args_list] == [
        {"target_path": _ENGINE_DIR}, {"target_path": _ENGINE_DIR},
    ]


@pytest.mark.asyncio
async def test_delete_tree_returns_false_when_server_error_persists():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=500)
    assert await fs.delete_tree(_DEVICE_DIR) is False
    # the retry budget is the production constant, not a restated number
    assert baas.invoke_http.call_count == teclaw_device_filesystem._REMOVE_MAX_ATTEMPTS


@pytest.mark.asyncio
async def test_delete_tree_server_error_retry_treats_engine_not_found_as_success():
    # First attempt 500: the engine's recursive attempt failed, possibly after
    # removing part of the tree. The retry answers the engine's FileNotFoundError
    # 404 for the same path — the tree is gone, the delete's goal is met.
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(status_code=500),
        _FakeResponse(status_code=404, json_data={"detail": _ENGINE_NOT_FOUND_DETAIL}),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is True
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_server_error_then_generic_404_stays_false():
    # After a 500, a retry 404 that does NOT name the missing path is route
    # ambiguity, not the engine's not-found verdict — fail closed.
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(status_code=500),
        _FakeResponse(status_code=404, json_data={"detail": "Not Found"}),
    ]
    assert await fs.delete_tree(_DEVICE_DIR) is False
    assert baas.invoke_http.call_count == 2


@pytest.mark.asyncio
async def test_delete_tree_returns_false_when_retry_also_fails():
    # Historical pin, rewritten for the bounded retry: the transport failure
    # class no longer fails on attempt 1, it fails after exactly two attempts.
    fs, baas = _fs()
    baas.invoke_http.side_effect = httpx.ReadTimeout("unknown outcome")
    assert await fs.delete_tree(_DEVICE_DIR) is False
    assert baas.invoke_http.call_count == 2


# ── reads (path now /api/v1/file/*) ──────────────────────────────────
@pytest.mark.asyncio
async def test_read_file_invokes_engine_api_and_returns_bytes():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(content=b"file-bytes")
    out = await fs.read_file(_DEVICE_PATH)
    assert out == b"file-bytes"
    kwargs = baas.invoke_http.call_args.kwargs
    assert kwargs["bind_id"] == 4242
    assert kwargs["port"] == 20003
    assert kwargs["path"] == "/api/v1/file/read"
    assert kwargs["tenant"] == "team_claw"
    assert kwargs["auth_header"] == "x-proxypass-token"
    assert kwargs["json"] == {"file_path": _ENGINE_PATH}


@pytest.mark.asyncio
async def test_read_file_returns_none_on_404():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=404)
    assert await fs.read_file(_DEVICE_PATH) is None


# ── download size guard & engine-413 mapping ──────────────────────────
@pytest.mark.asyncio
async def test_download_precheck_rejects_oversized_file_without_reading():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        json_data={
            "data": {
                "files": [
                    {"name": "foo.csv", "is_dir": False,
                     "size": _TECLAW_DOWNLOAD_SIZE_LIMIT + 1},
                ]
            }
        }
    )
    with pytest.raises(FileTooLargeError, match="too large for download"):
        await fs.read_file(_DEVICE_PATH, enforce_download_limit=True)
    # only the listing happened — no read was attempted
    assert baas.invoke_http.call_count == 1
    assert baas.invoke_http.call_args.kwargs["path"] == "/api/v1/file/list"


@pytest.mark.asyncio
async def test_download_precheck_passes_files_within_the_cap():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(
            json_data={"data": {"files": [{"name": "foo.csv", "is_dir": False, "size": 3}]}}
        ),
        _FakeResponse(content=b"file-bytes"),
    ]
    assert await fs.read_file(_DEVICE_PATH, enforce_download_limit=True) == b"file-bytes"
    assert [c.kwargs["path"] for c in baas.invoke_http.call_args_list] == [
        "/api/v1/file/list", "/api/v1/file/read",
    ]


@pytest.mark.asyncio
async def test_download_precheck_tolerates_a_listing_without_size():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        _FakeResponse(json_data={"data": {"files": [{"name": "foo.csv", "is_dir": False}]}}),
        _FakeResponse(content=b"file-bytes"),
    ]
    assert await fs.read_file(_DEVICE_PATH, enforce_download_limit=True) == b"file-bytes"


@pytest.mark.asyncio
async def test_download_precheck_tolerates_a_failed_listing():
    fs, baas = _fs()
    baas.invoke_http.side_effect = [
        httpx.ConnectError("listing down"),
        _FakeResponse(content=b"file-bytes"),
    ]
    assert await fs.read_file(_DEVICE_PATH, enforce_download_limit=True) == b"file-bytes"


@pytest.mark.asyncio
@pytest.mark.parametrize("preserve_read_errors", [False, True])
async def test_engine_413_maps_to_file_too_large(preserve_read_errors):
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=413)
    with pytest.raises(FileTooLargeError, match="HTTP 413"):
        await fs.read_file(
            _DEVICE_PATH, enforce_download_limit=False,
            preserve_read_errors=preserve_read_errors,
        )


@pytest.mark.asyncio
async def test_checked_read_maps_engine_413_to_file_too_large():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=413)
    with pytest.raises(FileTooLargeError, match="HTTP 413"):
        await fs.read_file_checked(_DEVICE_PATH, enforce_download_limit=True)


@pytest.mark.asyncio
async def test_list_dir_returns_engine_files():
    fs, baas = _fs()
    files = [{"name": "a.csv", "is_dir": False, "size": 3}]
    baas.invoke_http.return_value = _FakeResponse(json_data={"data": {"files": files}})
    out = await fs.list_dir(_DEVICE_PATH)
    assert out == files
    kwargs = baas.invoke_http.call_args.kwargs
    assert kwargs["path"] == "/api/v1/file/list"
    assert kwargs["json"] == {"dir_path": _ENGINE_PATH, "recursive": False}


@pytest.mark.asyncio
async def test_list_dir_returns_none_on_error():
    fs, baas = _fs()
    baas.invoke_http.side_effect = httpx.ConnectError("boom")
    assert await fs.list_dir("/some/dir") is None


@pytest.mark.asyncio
async def test_exists_true_when_read_succeeds():
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(content=b"x")
    assert await fs.exists(_DEVICE_PATH) is True


@pytest.mark.asyncio
async def test_exists_true_when_read_says_too_large():
    # HTTP 413 proves the file is there — it is only too large to read whole.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(status_code=413)
    assert await fs.exists(_DEVICE_PATH) is True


# ── http_info resolution (one binding lookup per path, not per file) ──
@pytest.mark.asyncio
async def test_many_reads_resolve_http_info_once():
    """A promotion sweep reads every file through ``/api/v1/file/read``; each read
    used to re-run ``get_http_info`` (an ``ac_entity_device_binding`` SELECT plus a
    BaaS ``/http-info`` round trip). The transport now resolves it once and reuses
    it for every read on the same path."""
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(content=b"x")

    for i in range(5):
        assert await fs.read_file(f"{_ENGINE_ROOT}/workspace/f{i}.txt") == b"x"

    baas.get_http_info.assert_called_once_with(
        bind_id=4242, port=20003, path="/api/v1/file/read",
        tenant="team_claw", device_uuid=None,
    )
    assert baas.invoke_http.call_count == 5
    resolved = baas.get_http_info.return_value
    assert all(
        c.kwargs["http_info"] is resolved for c in baas.invoke_http.call_args_list
    )


@pytest.mark.asyncio
async def test_list_and_read_resolve_once_per_engine_path():
    # ``http_url`` embeds the engine path, so list and read cannot share an entry.
    fs, baas = _fs()
    baas.invoke_http.return_value = _FakeResponse(
        content=b"x", json_data={"data": {"files": []}},
    )

    await fs.list_dir(_DEVICE_DIR, recursive=True)
    await fs.read_file(_DEVICE_PATH)
    await fs.read_file(_DEVICE_PATH)

    assert [c.kwargs["path"] for c in baas.get_http_info.call_args_list] == [
        "/api/v1/file/list", "/api/v1/file/read",
    ]


@pytest.mark.asyncio
async def test_rejected_token_is_refreshed_and_the_read_retried_once():
    fs, baas = _fs()
    stale, fresh = MagicMock(name="stale"), MagicMock(name="fresh")
    baas.get_http_info.side_effect = [stale, fresh]
    baas.invoke_http.side_effect = [
        _FakeResponse(status_code=401), _FakeResponse(content=b"ok"),
    ]

    assert await fs.read_file(_DEVICE_PATH) == b"ok"
    assert [c.kwargs["http_info"] for c in baas.invoke_http.call_args_list] == [
        stale, fresh,
    ]


@pytest.mark.asyncio
async def test_failed_resolution_reads_as_missing_and_is_not_cached():
    fs, baas = _fs()
    baas.get_http_info.side_effect = [RuntimeError("baas down"), MagicMock()]
    baas.invoke_http.return_value = _FakeResponse(content=b"x")

    assert await fs.read_file(_DEVICE_PATH) is None
    assert await fs.read_file(_DEVICE_PATH) == b"x"
    assert baas.get_http_info.call_count == 2


def test_resolver_builds_teclaw_fs_over_the_cloud_baas_transport():
    baas = MagicMock()
    resolver = DefaultDeviceFileSystemResolver(
        baas_service=baas, bot_repo=MagicMock(), binding_repo=MagicMock(),
        sandbox_client=MagicMock(),
    )
    ctx = MagicMock(provider="teclaw", bot_id="bot7", conn_info=_CONN_INFO)

    fs = resolver(ctx, _map)

    assert isinstance(fs, TeclawDeviceFileSystem)
    transport = fs._transport
    assert isinstance(transport, BaasInvokeTransport)
    assert transport._bind_id == 4242
    assert transport._engine_port == 20003
    assert transport._tenant == "team_claw"
    # teclaw never pinned an instance; BaaS keeps choosing the active one.
    assert transport._device_uuid is None
    assert transport._baas_service is baas
    # A fresh transport (and so a fresh http_info cache) per dispatch.
    assert resolver(ctx, _map)._transport is not transport
