"""The directory-list route distinguishes confirmed files from device failures."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from starlette.requests import Request

from agentclaw.community.adapters.http.openapi_v1.contracts import PageParams
from agentclaw.community.adapters.http.openapi_v1.resources.router import list_resources
from agentclaw.community.core.devices.services.device_context import DeviceOfflineError
from agentclaw.community.core.ports.resource_file_port import ListingFailed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "listing_status", "probe_result", "expected"),
    [
        ("notes/data.json", 400, False, "bad_path"),
        ("notes", 200, None, "page"),
        ("missing", 404, None, "page"),
        ("notes", 500, None, "upstream_error"),
        ("notes", 400, True, "upstream_error"),
        ("missing", 400, None, "upstream_error"),
        ("notes", 400, ListingFailed("Parent unavailable"), "upstream_error"),
        ("notes", 400, DeviceOfflineError("Device went offline"), "upstream_error"),
        ("", 400, None, "upstream_error"),
    ],
)
async def test_list_classifies_file_only_after_a_bad_directory_response(
    path, listing_status, probe_result, expected, caplog,
):
    upstream_request = httpx.Request("POST", "http://device.test/api/file/list")
    upstream_response = httpx.Response(listing_status, request=upstream_request)
    upstream_error = httpx.HTTPStatusError(
        "Device list failed", request=upstream_request, response=upstream_response
    )
    file_svc = SimpleNamespace(
        list_dir=AsyncMock(
            return_value=[],
            side_effect=upstream_error if listing_status != 200 else None,
        ),
        lookup_path_is_dir=AsyncMock(
            return_value=probe_result,
            side_effect=probe_result if isinstance(probe_result, Exception) else None,
        ),
    )
    runtime_context = object()
    bot_repo = Mock(get_by_id_and_owner=Mock(return_value={"active_engine": "aicoding"}))

    async def list_path():
        return await list_resources(
            page=PageParams(),
            user_id="u1",
            owner_id="u1",
            bot_id="bot-1",
            path=path,
            type=None,
            request=Request({"type": "http", "headers": [], "query_string": b""}),
            target={"runtime_context": runtime_context},
            bot_repo=bot_repo,
            file_svc=file_svc,
        )

    if expected == "bad_path":
        response = await list_path()
        assert response.status_code == 400
        assert json.loads(response.body)["message"] == "path must refer to a directory"
    elif expected == "page":
        response = await list_path()
        assert response.data.total == 0
    else:
        response = await list_path()
        assert response.status_code == 502
        assert json.loads(response.body) == {
            "code": 502000,
            "message": "Upstream service error",
            "data": None,
            "request_id": "",
        }
        assert any(
            record.exc_info is not None and record.exc_info[1] is upstream_error
            for record in caplog.records
        )

    file_svc.list_dir.assert_awaited_once()
    if path and listing_status == 400:
        # The probe reuses the listing's *resolution* kwargs only. ``checked``
        # is a listing-only capability flag: ``lookup_path_is_dir`` has no such
        # parameter, and splatting it in was a real-signature TypeError the
        # AsyncMock double could not catch.
        probe_kwargs = {
            k: v for k, v in file_svc.list_dir.await_args.kwargs.items()
            if k != "checked"
        }
        file_svc.lookup_path_is_dir.assert_awaited_once_with(**probe_kwargs)
    else:
        file_svc.lookup_path_is_dir.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_uses_classified_non_directory_verdict_without_second_probe():
    """A classified "path is a file" verdict answers the same 400, no probe.

    The device layer already identified the failure (the path exists but is a
    file), so the route must not spend a second ``lookup_path_is_dir`` round
    trip to say what the error already says — while the httpx-400 probe path
    above keeps backing providers that still raise the raw status.
    """
    from agentclaw.community.core.devices.services.device_filesystem import (
        DevicePathIsNotDirectoryError,
    )

    file_svc = SimpleNamespace(
        list_dir=AsyncMock(
            side_effect=DevicePathIsNotDirectoryError(
                "Path is not a directory: notes/data.json"
            )
        ),
        lookup_path_is_dir=AsyncMock(),
    )
    bot_repo = Mock(get_by_id_and_owner=Mock(return_value={"active_engine": "aicoding"}))

    response = await list_resources(
        page=PageParams(),
        user_id="u1",
        owner_id="u1",
        bot_id="bot-1",
        path="notes/data.json",
        type=None,
        request=Request({"type": "http", "headers": [], "query_string": b""}),
        target={"runtime_context": object()},
        bot_repo=bot_repo,
        file_svc=file_svc,
    )

    assert response.status_code == 400
    assert json.loads(response.body)["message"] == "path must refer to a directory"
    file_svc.list_dir.assert_awaited_once()
    file_svc.lookup_path_is_dir.assert_not_awaited()


@pytest.mark.asyncio
async def test_checked_listing_kwarg_conforms_to_real_service_signatures():
    """The checked listing must survive a signature-enforcing double.

    ``MagicMock(spec=...)`` rejects calls the real class cannot accept, so this
    pins the regression where the capability flag was splatted into a dict that
    the 400-probe also consumed — ``lookup_path_is_dir`` has no ``checked``
    parameter, and the TypeError it raised was swallowed into a misleading 502.
    """
    from unittest.mock import AsyncMock, MagicMock

    from agentclaw.community.core.services.resource_file_service import (
        ResourceFileService,
    )

    upstream_request = httpx.Request("POST", "http://device.test/api/file/list")
    svc = MagicMock(spec=ResourceFileService)
    svc.list_dir = AsyncMock(
        side_effect=httpx.HTTPStatusError(
            "Device list failed",
            request=upstream_request,
            response=httpx.Response(400, request=upstream_request),
        )
    )
    svc.lookup_path_is_dir = AsyncMock(return_value=False)

    runtime_context = object()
    bot_repo = Mock(get_by_id_and_owner=Mock(return_value={"active_engine": "aicoding"}))

    response = await list_resources(
        page=PageParams(),
        user_id="u1",
        owner_id="u1",
        bot_id="bot-1",
        path="some/path",
        type=None,
        request=Request({"type": "http", "headers": [], "query_string": b""}),
        target={"runtime_context": runtime_context},
        bot_repo=bot_repo,
        file_svc=svc,
    )

    # With a conforming probe the 400 resolves to the "path is a file" verdict,
    # never a swallow-induced 502.
    assert response.status_code == 400
    svc.list_dir.assert_awaited_once()
    svc.lookup_path_is_dir.assert_awaited_once()
    assert "checked" not in svc.lookup_path_is_dir.await_args.kwargs
    assert svc.list_dir.await_args.kwargs.get("checked") is True
