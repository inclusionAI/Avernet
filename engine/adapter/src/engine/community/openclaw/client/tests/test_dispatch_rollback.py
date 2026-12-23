"""Rollback contract: request failures cannot poison later explicit requests."""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock

import pytest

from engine.community.openclaw.client.chat_stream import chat_stream_events
from engine.community.openclaw.client.tests.test_gateway_client import (
    _fire_event,
    _make_client,
)
from engine.community.openclaw.protocol import ErrorCodes, ErrorShape, ResponseFrame


async def collect(client, run, *, timeout_ms=100):
    return [event async for event in client.chat_stream(
        "rollback-session", run, idempotency_key=run, timeout_ms=timeout_ms,
    )]


def final(client, run, text="answer"):
    _fire_event(client, "chat", {
        "sessionKey": "rollback-session", "runId": run,
        "state": "final", "text": text,
    })


@pytest.mark.parametrize("failure", ["silence", "rpc_timeout", "rpc_error", "stream_error", "aborted", "empty"])
async def test_failed_request_does_not_block_or_replay_next_request(monkeypatch, failure):
    monkeypatch.setenv("OPENCLAW_EARLY_FINAL_GRACE_SECONDS", "0.001")
    client = _make_client()
    sent = []

    async def send(method, params, **kwargs):
        assert method == "chat.send", "Rollback must not abort or retry upstream work"
        run = params["idempotencyKey"]
        sent.append(run)
        if run == "first":
            if failure == "rpc_timeout":
                raise TimeoutError("ACK unavailable")
            if failure == "rpc_error":
                return ResponseFrame.err_response("ack", ErrorShape("UNAVAILABLE", "unavailable"))
            if failure in {"stream_error", "aborted"}:
                _fire_event(client, "chat", {
                    "runId": run, "state": "error" if failure == "stream_error" else "aborted",
                })
            elif failure == "empty":
                final(client, run, "")
        else:
            final(client, "first", "late result from previous request")
            final(client, run, "next reply")
            final(client, run, "duplicate final")
        return ResponseFrame.ok_response("ack", {"runId": run, "status": "started"})

    client.send_request = send
    if failure == "rpc_timeout":
        # A pre-ACK timeout now triggers a best-effort upstream connection
        # recycle (never a replay — contract in client/README.md). Mock the
        # cycle and drive the flow through the production generator
        # (chat_stream_events) so this test keeps asserting pure dispatch
        # semantics: the failed request neither blocks nor replays the next
        # request, and the recycle is observable.
        client.disconnect = AsyncMock()
        client.connect = AsyncMock()
        records: list[str] = []

        class _RecycleHandler(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())

        handler = _RecycleHandler()
        logging.getLogger("openclaw-client").addHandler(handler)
        try:
            with pytest.raises(TimeoutError, match="ACK unavailable"):
                await anext(chat_stream_events(
                    client, "rollback-session", "first",
                    timeout_ms=10, idempotency_key="first",
                ))
        finally:
            logging.getLogger("openclaw-client").removeHandler(handler)
        client.disconnect.assert_awaited_once()
        client.connect.assert_awaited_once()
        assert any("pre_ack_connection_recycle" in r for r in records)
    else:
        first = await collect(client, "first", timeout_ms=10)
        assert len(first) == 1
        if failure == "silence":
            assert first[0]["errorCode"] == ErrorCodes.AGENT_TIMEOUT
        assert first[0].get("errorCode") != "DISPATCH_UNCONFIRMED"
    assert not any(client._event_listeners.values())
    second = await collect(client, "second")
    assert [(item["state"], item["text"]) for item in second] == [("final", "next reply")]
    assert sent == ["first", "second"]
    assert not any(client._event_listeners.values())


async def test_overlapping_requests_are_left_to_native_gateway_queueing():
    client = _make_client()
    sent = []
    ready = {run: asyncio.Event() for run in ("first", "second")}

    async def send(method, params, **kwargs):
        assert method == "chat.send"
        run = params["idempotencyKey"]
        sent.append(run)
        ready[run].set()
        return ResponseFrame.ok_response("ack", {"runId": run, "status": "started"})

    client.send_request = send
    tasks = []
    try:
        tasks.append(asyncio.create_task(collect(client, "first", timeout_ms=2000)))
        await asyncio.wait_for(ready["first"].wait(), 1)
        tasks.append(asyncio.create_task(collect(client, "second", timeout_ms=2000)))
        await asyncio.wait_for(ready["second"].wait(), 1)
        assert sent == ["first", "second"]
        final(client, "first", "first answer")
        final(client, "second", "second answer")
        results = await asyncio.gather(*tasks)
        assert [[event["text"] for event in result] for result in results] == [
            ["first answer"], ["second answer"],
        ]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert not any(client._event_listeners.values())


async def test_event_timeout_is_not_an_absolute_request_deadline():
    client = _make_client()
    ready = asyncio.Event()

    async def send(method, params, **kwargs):
        ready.set()
        return ResponseFrame.ok_response("ack", {"runId": "long", "status": "started"})

    async def produce():
        await ready.wait()
        for i in range(6):
            await asyncio.sleep(0.04)
            _fire_event(client, "chat", {"runId": "long", "state": "delta", "text": str(i)})
        final(client, "long")

    client.send_request = send
    producer = asyncio.create_task(produce())
    try:
        events = await collect(client, "long", timeout_ms=100)
        assert [event["state"] for event in events] == ["delta"] * 6 + ["final"]
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)
    assert not any(client._event_listeners.values())


@pytest.mark.parametrize("approved", [True, False])
async def test_approval_resolution_still_uses_existing_upstream_decision(approved):
    client = _make_client()
    client.send_request = AsyncMock(return_value=ResponseFrame.ok_response("ack", {}))
    assert (await client.approval_resolve("approval-id", approved, comment="reviewed"))["success"]
    client.send_request.assert_awaited_once_with("exec.approval.resolve", {
        "approvalId": "approval-id", "requestId": "approval-id", "approved": approved,
        "decision": "approved" if approved else "denied", "comment": "reviewed",
    })


async def test_downstream_close_releases_listeners_without_aborting_task():
    client = _make_client()

    async def send(method, params, **kwargs):
        assert method == "chat.send"
        _fire_event(client, "chat", {"runId": "first", "state": "delta", "text": "partial"})
        return ResponseFrame.ok_response("ack", {"runId": "first", "status": "started"})

    client.send_request = AsyncMock(side_effect=send)
    stream = client.chat_stream("rollback-session", "first", idempotency_key="first")
    assert (await anext(stream))["state"] == "delta"
    await stream.aclose()
    assert client.send_request.await_count == 1
    assert not any(client._event_listeners.values())
