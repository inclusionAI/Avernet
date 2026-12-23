from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from engine.community.openclaw.client.chat_stream import chat_stream_events
from engine.community.openclaw.client.tests.test_gateway_client import _make_client
from engine.community.openclaw.protocol import ResponseFrame


def _recyclable_client():
    client = _make_client()
    client.disconnect = AsyncMock()
    client.connect = AsyncMock()
    return client


async def test_pre_ack_timeout_recycles_connection_without_resend():
    client = _recyclable_client()
    sends: list[str] = []

    async def send(method, params):
        sends.append(params["idempotencyKey"])
        raise TimeoutError("Request timeout: chat.send")

    client.send_request = send
    # Drive through the production generator (chat_stream_events) so the
    # recycle is asserted on the code path that actually runs in production.
    with pytest.raises(TimeoutError, match="Request timeout: chat.send"):
        await anext(chat_stream_events(
            client, "sk", "hello", idempotency_key="new", on_ack=AsyncMock(),
        ))
    # Exactly one send: the adapter never replays an application request
    # (connection-recovery contract in client/README.md).
    assert sends == ["new"]
    client.disconnect.assert_awaited_once()
    client.connect.assert_awaited_once()
    assert not any(client._event_listeners.values())

    # The caller's next attempt is admitted on the fresh connection and
    # completes normally — the recurring-failure loop is broken.
    async def send_ok(method, params):
        sends.append(params["idempotencyKey"])
        return ResponseFrame.ok_response("upstream", {"runId": "actual", "status": "ok"})

    client.send_request = send_ok
    ack = AsyncMock()
    events = [event async for event in client.chat_stream("sk", "hello", idempotency_key="retry", on_ack=ack)]
    assert events == []
    ack.assert_awaited_once()
    assert sends == ["new", "retry"]
    client.disconnect.assert_awaited_once()
    client.connect.assert_awaited_once()


async def test_pre_ack_timeout_skips_recycle_when_other_rpcs_in_flight():
    client = _recyclable_client()
    # An unrelated request is still waiting on this connection: cycling it
    # would take that request down with us, so the timeout must propagate
    # without touching the connection.
    client._pending_requests["other-rpc"] = asyncio.get_event_loop().create_future()

    async def send(method, params):
        raise TimeoutError("Request timeout: chat.send")

    client.send_request = send
    with pytest.raises(TimeoutError, match="Request timeout: chat.send"):
        await anext(client.chat_stream("sk", "hello", on_ack=AsyncMock()))
    client.disconnect.assert_not_awaited()
    client.connect.assert_not_awaited()
    assert not any(client._event_listeners.values())


async def test_pre_ack_timeout_recycle_failure_does_not_mask_timeout():
    client = _recyclable_client()
    client.connect = AsyncMock(side_effect=ConnectionError("Failed to connect"))
    client.send_request = AsyncMock(side_effect=TimeoutError("Request timeout: chat.send"))
    with pytest.raises(TimeoutError, match="Request timeout: chat.send"):
        await anext(client.chat_stream("sk", "hello", on_ack=AsyncMock()))
    # Best-effort recycle ran once and failed; the original timeout is the
    # error the caller still sees.
    client.disconnect.assert_awaited_once()
    client.connect.assert_awaited_once()
    assert not any(client._event_listeners.values())
