"""Send-only retry limits, stable provider identity and unchanged polling failures."""

import asyncio
import json
import logging
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver import (
    openapi_bot_delivery,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotError,
)
from agentclaw.community.core.task.context_collab.l5_methods.replanning_conversation import (
    wait_for_replanning_run,
)


@pytest.fixture
def retry_sleep(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(openapi_bot_delivery.asyncio, "sleep", sleep)
    return sleep


def delivery(handler, **kwargs):
    return L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key=kwargs.pop("api_key", "test-key"),
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [0, 1, 2, 3])
@pytest.mark.parametrize("message_id", [None, "reserved-bootstrap-key"])
async def test_send_retries_reuse_one_key_and_stop_immediately_on_success(
    retry_sleep, caplog, failures, message_id
):
    requests = []
    accepted_runs = {}

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        # Simulate the provider accepting a message before its response is lost.
        key = body["message_id"]
        accepted_runs.setdefault(key, "existing-session")
        if len(requests) <= failures:
            raise httpx.ReadTimeout("private provider detail", request=request)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"message_id": key, "session_id": accepted_runs[key]},
            },
        )

    with caplog.at_level(logging.ERROR):
        result = await delivery(handler).send_message(
            bot_id="worker:owner",
            message="private prompt",
            metadata={"session_id": "existing-session"},
            message_id=message_id,
        )
    assert len(requests) == failures + 1
    assert retry_sleep.await_count == failures
    assert all(call.args == (1.0,) for call in retry_sleep.await_args_list)
    assert all(body == requests[0] for body in requests)
    assert len(accepted_runs) == 1
    assert result.run_id == requests[0]["message_id"]
    assert result.session_id == "existing-session"
    if message_id is None:
        assert UUID(result.run_id).version == 4
    else:
        assert result.run_id == message_id
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == failures
    for index, message in enumerate(errors, start=1):
        assert message.startswith("CONTEXT_COLLAB_ERROR, ")
        assert f"attempt={index} max_attempts=4 retrying=True" in message
        assert "elapsed_ms=" in message
        assert "private" not in message and "test-key" not in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected_reason",
    [
        (400, "error_reason=BaaS Open-API bad request: 400"),
        (401, "error_reason=BaaS Open-API authorization failed: 401"),
        (403, "error_reason=BaaS Open-API authorization failed: 403"),
        (429, "error_reason=BaaS Open-API rate limit"),
        (503, "error_reason=BaaS Open-API server error: 503"),
        ("transport", "error_reason=BaaS Open-API transport failed: ConnectError"),
        ("business", "error_reason=send_message was rejected by BaaS (code=1)"),
        ("json", "error_reason=BaaS Open-API response is not valid JSON"),
        ("data", "error_reason=send_message response data must be a JSON object"),
        ("run", "error_reason=Bot delivery returned no run/message id"),
        ("session", "error_reason=Bot delivery returned an invalid session id"),
    ],
)
async def test_send_exhaustion_raises_after_initial_attempt_and_three_retries(
    retry_sleep, caplog, failure, expected_reason
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        if type(failure) is int:
            return httpx.Response(failure)
        if failure == "transport":
            raise httpx.ConnectError("private transport detail", request=request)
        if failure == "json":
            return httpx.Response(200, text="private invalid JSON")
        data = {"message_id": "run", "session_id": "session"}
        if failure == "data":
            data = []
        elif failure == "run":
            data.pop("message_id")
        elif failure == "session":
            data["session_id"] = ""
        return httpx.Response(
            200,
            json={
                "code": 1 if failure == "business" else 0,
                "message": "private response detail",
                "data": data,
            },
        )

    with caplog.at_level(logging.ERROR), pytest.raises(OpenApiBotError):
        await delivery(handler).send_message(
            bot_id="worker:owner", message="private prompt", metadata={}
        )
    assert len(requests) == 4
    assert retry_sleep.await_count == 3
    assert all(body == requests[0] for body in requests)
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 5  # Four attempts plus the final public boundary failure.
    assert "attempt=4 max_attempts=4 retrying=False" in errors[-2]
    assert all(message.startswith("CONTEXT_COLLAB_ERROR, ") for message in errors)
    assert all(expected_reason in message for message in errors)
    assert all(
        "private" not in message and "test-key" not in message for message in errors
    )


@pytest.mark.asyncio
async def test_exhaustion_preserves_the_last_transport_exception(retry_sleep):
    failures = []

    def handler(request):
        error = httpx.ReadTimeout(f"failure-{len(failures)}", request=request)
        failures.append(error)
        raise error

    with pytest.raises(OpenApiBotError) as caught:
        await delivery(handler).send_message(
            bot_id="worker", message="task", metadata={}
        )
    assert len(failures) == 4
    assert caught.value.__cause__ is failures[-1]


@pytest.mark.asyncio
async def test_send_retries_refresh_lazy_credentials(retry_sleep):
    keys = iter(["old-key", "new-key"])
    seen = []

    def handler(request):
        seen.append(request.headers["authorization"])
        if len(seen) == 1:
            return httpx.Response(401)
        return httpx.Response(200, json={"data": {"message_id": "run"}})

    await delivery(handler, api_key=lambda: next(keys)).send_message(
        bot_id="worker", message="task", metadata={}
    )
    assert seen == ["Bearer old-key", "Bearer new-key"]
    retry_sleep.assert_awaited_once_with(1.0)


@pytest.mark.asyncio
@pytest.mark.parametrize("during_backoff", [False, True])
async def test_cancellation_never_retries_or_logs_an_error(
    retry_sleep, caplog, during_backoff
):
    requests = []

    def handler(request):
        requests.append(request)
        if during_backoff:
            return httpx.Response(503)
        raise asyncio.CancelledError()

    if during_backoff:
        retry_sleep.side_effect = asyncio.CancelledError()
    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await delivery(handler).send_message(
            bot_id="worker", message="task", metadata={}
        )
    assert len(requests) == 1
    assert retry_sleep.await_count == int(during_backoff)
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == int(during_backoff)
    assert any("state=cancelled" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values", [{"bot_id": " "}, {"message": " "}, {"message_id": " "}]
)
async def test_invalid_input_fails_before_transport_without_retry(retry_sleep, values):
    requests = []
    options = {"bot_id": "worker", "message": "task", "metadata": {}, **values}
    with pytest.raises(OpenApiBotError):
        await delivery(lambda request: requests.append(request)).send_message(**options)
    assert requests == []
    retry_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("polling", ["get_run", "planner", "send_and_wait"])
async def test_polling_errors_are_not_retried_and_do_not_resend(retry_sleep, polling):
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.method == "POST":
            return httpx.Response(200, json={"data": {"message_id": "run"}})
        return httpx.Response(503)

    client = delivery(handler)
    with pytest.raises(OpenApiBotError, match="server error: 503"):
        if polling == "get_run":
            await client.get_run("run")
        elif polling == "planner":
            await wait_for_replanning_run(client, "run")
        else:
            await client.send_and_wait_async(bot_id="planner", message="feedback")
    assert calls == (["POST", "GET"] if polling == "send_and_wait" else ["GET"])
    retry_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_run_is_not_resubmitted(retry_sleep):
    calls = []

    def handler(request):
        calls.append(request.method)
        data = (
            {"message_id": "run"} if request.method == "POST" else {"status": "FAILED"}
        )
        return httpx.Response(200, json={"code": 0, "data": data})

    result = await delivery(handler).send_and_wait_async(
        bot_id="planner", message="task"
    )
    assert result == {"status": "FAILED"}
    assert calls == ["POST", "GET"]
    retry_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_unexpected_programming_errors_are_not_retried(retry_sleep):
    requests = []
    error = RuntimeError("programming failure")

    def handler(request):
        requests.append(request)
        raise error

    with pytest.raises(RuntimeError) as caught:
        await delivery(handler).send_message(
            bot_id="worker", message="task", metadata={}
        )
    assert caught.value is error
    assert len(requests) == 1
    retry_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_payload_is_frozen_against_caller_metadata_mutations(retry_sleep):
    metadata = {"session_id": "original-session", "sender_options": {"from": "owner"}}
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": {"message_id": "run"}})

    async def mutate(_):
        metadata["session_id"] = "different-session"
        metadata["sender_options"]["from"] = "different-owner"

    retry_sleep.side_effect = mutate
    await delivery(handler).send_message(
        bot_id="worker", message="task", metadata=metadata
    )
    assert len(requests) == 2
    assert requests[0] == requests[1]
    assert requests[1]["metadata"] == {
        "session_id": "original-session",
        "sender_options": {"from": "owner"},
    }
