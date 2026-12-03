"""Redirect rejection for device-pinned session HTTP and chat WebSocket calls."""

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from secbaas.community.core.service.bot_run._async_session_client import (
    AsyncSessionClient,
)
from secbaas.community.core.service.bot_run._bot_websocket_client import (
    BotWebSocketClient,
    _NonRedirectingConnect,
)


@pytest.mark.asyncio
async def test_pinned_request_rejects_redirect_even_with_success_body() -> None:
    client = AsyncSessionClient(
        base_url="https://api.example.test/device-A", follow_redirects=False
    )
    response = MagicMock(spec=aiohttp.ClientResponse, status=307)
    response.json.return_value = {"success": True, "data": {"id": "s1"}}
    session = MagicMock(spec=aiohttp.ClientSession, closed=False)
    session.request.return_value.__aenter__.return_value = response

    with (
        patch.object(client, "_get_session", return_value=session),
        pytest.raises(
            RuntimeError, match="Pinned session endpoint returned a redirect"
        ),
    ):
        await client.get_session("s1", "openclaw")

    session.request.assert_called_once_with(
        "GET",
        "https://api.example.test/device-A/api/sessions/czE=?engine=openclaw",
        json=None,
        headers={},
        allow_redirects=False,
    )


@pytest.mark.asyncio
async def test_pinned_connect_does_not_follow_same_host_device_redirect() -> None:
    client = BotWebSocketClient(
        "wss://proxy.example.test/device-A/ws", follow_redirects=False
    )
    redirect = InvalidStatus(
        Response(307, "Temporary Redirect", Headers({"Location": "/device-B/ws"}))
    )
    conn = MagicMock(handshake=AsyncMock(side_effect=redirect))
    create_connection = AsyncMock(return_value=conn)

    with (
        patch.object(_NonRedirectingConnect, "create_connection", create_connection),
        pytest.raises(InvalidStatus, match="307"),
    ):
        await client.connect()

    create_connection.assert_awaited_once()
    conn.transport.abort.assert_called_once()
    assert not client.connected
