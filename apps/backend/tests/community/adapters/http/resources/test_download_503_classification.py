"""The shared 503 text must still surface which device class actually fired.

``download_file`` and ``preview_file`` map both ``DeviceOfflineError`` and
``DeviceConnectionUnavailableError`` to the same client-facing 503 detail. To
attribute an online 503 sample to the retryable transport class vs a real
offline condition, each handler records the exception class name in the log
before raising — these tests pin that evidence line and the unchanged 503
contract for both endpoints.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock
import inspect
import logging

import pytest
from fastapi import HTTPException

from agentclaw.community.adapters.http.resources import file_router
from agentclaw.community.core.devices.services.device_context import (
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [DeviceOfflineError, DeviceConnectionUnavailableError])
async def test_download_503_keeps_contract_and_records_device_class(
    monkeypatch, caplog, error
):
    monkeypatch.setattr(
        file_router, "_resolve_params", lambda *args, **kwargs: ("owner", "bot", "openclaw")
    )
    handler = inspect.unwrap(file_router.download_file)
    service = SimpleNamespace(
        read_file=AsyncMock(side_effect=error("unavailable"))
    )

    with caplog.at_level(logging.WARNING, logger=file_router.logger.name):
        with pytest.raises(HTTPException) as raised:
            await handler(
                path="a.txt", bot_id="bot", engine_type=None, owner_id="owner",
                publish_id=None, device_uuid=None,
                ctx=SimpleNamespace(), bot_repo=object(), file_svc=service,
            )

    assert raised.value.status_code == 503
    assert raised.value.detail == "Device temporarily unavailable"
    assert isinstance(raised.value.__cause__, error)
    # The one observable distinction between the two classes sharing this 503.
    assert any(
        error.__name__ in record.message and "[download_files]" in record.message
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_preview_503_keeps_contract_and_records_device_class(monkeypatch, caplog):
    monkeypatch.setattr(
        file_router, "_resolve_params", lambda *args, **kwargs: ("owner", "bot", "openclaw")
    )
    monkeypatch.setattr(
        file_router, "_authorize_preview_bot", lambda **kwargs: "owner"
    )
    monkeypatch.setattr(file_router, "_validate_preview_publish", lambda **kwargs: None)
    handler = inspect.unwrap(file_router.preview_file)
    service = SimpleNamespace(
        read_file=AsyncMock(side_effect=DeviceConnectionUnavailableError("unavailable"))
    )

    with caplog.at_level(logging.WARNING, logger=file_router.logger.name):
        with pytest.raises(HTTPException) as raised:
            await handler(
                path="a.txt", max_size=1024, bot_id="bot", engine_type=None,
                owner_id="owner", publish_id=None, device_uuid=None,
                ctx=SimpleNamespace(user_id="u1"), bot_repo=object(),
                collaborator_svc=object(), publish_repo=object(),
                file_svc=service,
            )

    assert raised.value.status_code == 503
    assert raised.value.detail == "Device temporarily unavailable"
    assert isinstance(
        raised.value.__cause__, DeviceConnectionUnavailableError
    )
    records = [r.message for r in caplog.records]
    assert any(
        "DeviceConnectionUnavailableError" in m and "[preview_files]" in m
        for m in records
    )


@pytest.mark.asyncio
async def test_preview_succeeds_without_classification_log(monkeypatch, caplog):
    """The evidence line is failure-only: a healthy preview logs nothing new."""
    monkeypatch.setattr(
        file_router, "_resolve_params", lambda *args, **kwargs: ("owner", "bot", "openclaw")
    )
    monkeypatch.setattr(
        file_router, "_authorize_preview_bot", lambda **kwargs: "owner"
    )
    monkeypatch.setattr(file_router, "_validate_preview_publish", lambda **kwargs: None)
    handler = inspect.unwrap(file_router.preview_file)
    service = SimpleNamespace(read_file=AsyncMock(return_value=b"0123456789"))

    response = await handler(
        path="a.txt", max_size=1024, bot_id="bot", engine_type=None,
        owner_id="owner", publish_id=None, device_uuid=None,
        ctx=SimpleNamespace(user_id="u1"), bot_repo=object(),
        collaborator_svc=object(), publish_repo=object(),
        file_svc=service,
    )

    assert response.success is True
    assert response.data.content == "0123456789"
    assert not any(
        "[preview_files]" in record.message for record in caplog.records
    )
