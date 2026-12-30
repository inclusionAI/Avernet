"""GET /files: the console listing classifies device unavailability as 503.

Round-3 rework regression for review 6554046981: ``list_files`` used to call the
file service without ``checked=True``, so an exhausted transport timeout escaped
to the app-fallback handler as HTTP 500 on the console listing route — while its
siblings ``download_file``/``preview_file`` already translated the classified
``DeviceOfflineError``/``DeviceConnectionUnavailableError`` into a retryable 503.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from agentclaw.community.adapters.http.resources.file_router import list_files
from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)


def _ctx():
    return SimpleNamespace(user_id="u_owner", bot_id="default")


def _bot_repo():
    return Mock(get_by_id_and_owner=Mock(return_value={"active_engine": "aicoding"}))


def _file_svc(side_effect=None, return_value=None):
    return SimpleNamespace(
        list_dir=AsyncMock(
            side_effect=side_effect,
            return_value=return_value if return_value is not None else [],
        )
    )


async def _list(path="", file_svc=None, **overrides):
    kwargs = dict(
        path=path,
        bot_id=None,
        engine_type=None,
        owner_id=None,
        publish_id=None,
        device_uuid=None,
        ctx=_ctx(),
        bot_repo=_bot_repo(),
        file_svc=file_svc,
    )
    kwargs.update(overrides)
    return await list_files(**kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unavailable",
    [
        DeviceOfflineError("Device is offline"),
        DeviceConnectionUnavailableError("Device connection unavailable"),
    ],
    ids=["offline", "connection_unavailable"],
)
async def test_checked_listing_translates_classified_unavailability_to_503(unavailable):
    """The listing opts into the checked seam and reports 503, not 500.

    A raw transport timeout never reaches this route as-is: the checked seam
    (``BaasDeviceFileSystem.list_dir_checked`` → ``raise_if_unavailable``)
    classifies it into one of these two errors before the router sees anything
    — that classification is pinned by
    ``test_list_dir_checked_classifies_transport_failure``; this test pins the
    route's translation contract.
    """
    file_svc = _file_svc(side_effect=unavailable)

    with pytest.raises(HTTPException) as raised:
        await _list(path="ws", file_svc=file_svc)

    assert raised.value.status_code == 503
    assert raised.value.detail == "Device temporarily unavailable"
    # The classified failure can only arrive through the checked seam.
    assert file_svc.list_dir.await_args.kwargs.get("checked") is True


@pytest.mark.asyncio
async def test_checked_listing_keeps_value_error_as_400():
    """Negative counterexample: a caller verdict (ValueError) is not unavailability.

    The 503 translation must not swallow the route's existing 400 mapping —
    only the two classified device-unavailability errors translate.
    """
    file_svc = _file_svc(side_effect=ValueError("invalid path"))

    with pytest.raises(HTTPException) as raised:
        await _list(path="..", file_svc=file_svc)

    assert raised.value.status_code == 400
    assert raised.value.detail == "invalid path"
    assert file_svc.list_dir.await_args.kwargs.get("checked") is True
