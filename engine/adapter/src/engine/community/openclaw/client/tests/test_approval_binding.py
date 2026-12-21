import asyncio

import pytest

from engine.community.openclaw.client.tests.test_gateway_client import (
    ResponseFrame, _fire_event, _make_client,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("second", ["other", "session"])
async def test_strict_and_legacy_approval_ownership(second):
    client = _make_client()
    sent = []
    ready = asyncio.Event()

    async def send(method, params):
        run = params["idempotencyKey"]
        sent.append(run)
        if len(sent) == 2:
            ready.set()
        return ResponseFrame(id="req", ok=True, payload={"runId": run})

    client.send_request = send

    async def collect(session, run, strict):
        return [p.get("approvalId") async for p in client.chat_stream(
            session, "hello", idempotency_key=run, strict_approval_binding=strict,
        ) if p.get("state") == "approval_requested"]

    responses = asyncio.gather(collect("session", "r1", True), collect(second, "r2", False))
    await asyncio.wait_for(ready.wait(), 2)
    for event_id, routing in [
        ("anonymous", {}),
        ("nested", {"request": {"sessionKey": "session"}}),
        ("conflict", {"runId": "r1", "request": {"sessionKey": "foreign"}}),
        ("first", {"runId": "r1"}),
        ("second", {"request": {"runId": "r2"}}),
    ]:
        _fire_event(client, "exec.approval.requested", {"id": event_id, **routing})
    for run in sent:
        _fire_event(client, "chat", {"runId": run, "state": "final", "text": "done"})
    first, other = await asyncio.wait_for(responses, 2)
    assert first == (["nested", "first"] if second == "other" else ["first"])
    assert other == ["second"]
    assert not client._approval_streams
