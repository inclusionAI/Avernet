"""Direct L1 BaaS Open-API delivery contract tests."""

import json
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    L1OpenApiBotDelivery,
    OpenApiBotError,
)


def delivery(handler):
    return L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key="secret-key",
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout,expected", [(None, 60.0), (12.5, 12.5)])
async def test_http_timeout_defaults_to_one_minute_and_preserves_explicit_override(
    timeout, expected
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"code": 0, "data": {"status": "RUNNING"}})

    options = {} if timeout is None else {"timeout": timeout}
    client = L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key="secret-key",
        transport=httpx.MockTransport(handler),
        **options,
    )
    await client.get_run("run-1")
    assert len(requests) == 1
    assert requests[0].extensions["timeout"] == {
        "connect": expected,
        "read": expected,
        "write": expected,
        "pool": expected,
    }


@pytest.mark.asyncio
async def test_send_message_calls_baas_openapi_and_returns_real_handles():
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"message_id": "run-1", "session_id": "session-1"},
            },
        )

    result = await delivery(handler).send_message(
        bot_id="worker:owner",
        message="build the feature",
        metadata={"sender_options": {"from": "owner"}},
        message_id="stage-execution:1",
    )

    assert result.run_id == "run-1"
    assert result.session_id == "session-1"
    assert len(requests) == 1
    assert requests[0].url.path == "/openapi/v1/messages"
    assert requests[0].headers["authorization"] == "Bearer secret-key"
    body = requests[0].read()
    assert b'"bot_id":"worker:owner"' in body
    assert b'"message_id":"stage-execution:1"' in body


@pytest.mark.asyncio
async def test_get_session_runtime_status_uses_the_runtime_status_endpoint():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/openapi/v1/sessions/runtime/status"
        assert request.url.params["session_id"] == "session-1"
        assert request.url.params["bot_id"] == "worker:owner"
        assert request.url.params["lifecycle_stage"] == "online"
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "session_id": "session-1",
                    "found": True,
                    "run_id": "run-1",
                    "state": "running",
                    "started_at": 1,
                    "last_event_seq": 2,
                },
            },
        )

    observation = await delivery(handler).get_session_runtime_status(
        "session-1", bot_id="worker:owner", lifecycle_stage="online"
    )
    assert observation.found is True
    assert observation.run_id == "run-1"
    assert observation.state == "running"


@pytest.mark.asyncio
async def test_get_session_messages_quotes_engine_session_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode() == (
            "/openapi/v1/sessions/agent%3Amain%3Asession%3A1/messages?limit=50&bot_id=worker%3Aowner"
        )
        assert request.url.params["limit"] == "50"
        return httpx.Response(
            200,
            json={"code": 0, "data": {"messages": [{"role": "assistant"}]}},
        )

    messages = await delivery(handler).get_session_messages(
        "agent:main:session:1", limit=50, bot_id="worker:owner"
    )
    assert messages == [{"role": "assistant"}]


class HttpxCallingException(Exception):
    """Model ant_baselib's tracer wrapper without importing it."""


def _tracer_buildup(request: httpx.Request) -> None:
    """Model a patched client re-raising transport failures as a plain wrapper."""
    failure = httpx.ReadTimeout("private transport detail", request=request)
    raise HttpxCallingException("Error in httpx send hook") from failure


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "wrapper_shape",
    ["direct_cause", "nested_cause", "without_http_cause", "unrelated_failure"],
)
async def test_request_classifies_tracer_wrapped_transport_failures(wrapper_shape):
    if wrapper_shape == "direct_cause":

        def handler(request: httpx.Request):
            _tracer_buildup(request)

    elif wrapper_shape == "nested_cause":

        def handler(request: httpx.Request):
            failure = httpx.ReadTimeout("private transport detail", request=request)
            inner = HttpxCallingException("inner hook wrapper")
            inner.__cause__ = failure
            raise HttpxCallingException("Error in httpx send hook") from inner

    elif wrapper_shape == "without_http_cause":

        def handler(request: httpx.Request):
            raise HttpxCallingException("Error in httpx send hook")

    else:

        def handler(request: httpx.Request):
            raise ValueError("private non-transport failure")

    client = delivery(handler)
    if wrapper_shape in ("without_http_cause", "unrelated_failure"):
        with pytest.raises((HttpxCallingException, ValueError)):
            await client.get_session_messages("session-1", limit=1)
        return
    with pytest.raises(OpenApiBotError) as caught:
        await client.get_session_messages("session-1", limit=1)
    assert str(caught.value) == "BaaS Open-API transport failed"
    assert isinstance(caught.value.__cause__, httpx.ReadTimeout)


@pytest.mark.asyncio
async def test_send_message_recovers_when_tracer_wraps_a_transient_transport_failure(
    monkeypatch,
):
    from unittest.mock import AsyncMock

    from agentclaw.community.core.task.context_collab.l1_interoperate_deliver import (
        openapi_bot_delivery,
    )

    monkeypatch.setattr(openapi_bot_delivery.asyncio, "sleep", AsyncMock())
    attempts = []

    def handler(request: httpx.Request):
        if request.url.path.endswith("/messages") and request.method == "POST":
            attempts.append(request)
            if len(attempts) == 1:
                _tracer_buildup(request)
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"message_id": "run-2", "session_id": "session-2"},
                },
            )
        raise AssertionError("unexpected path")

    result = await delivery(handler).send_message(
        bot_id="worker:owner", message="retry me", metadata={}
    )
    assert result.run_id == "run-2"
    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_cancel_run_requires_baas_acceptance():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/openapi/v1/runs/run-1/abort"
        return httpx.Response(200, json={"code": 0, "data": {"ok": True}})

    await delivery(handler).cancel_run("run-1")


@pytest.mark.asyncio
async def test_cancel_run_rejects_a_business_rejection():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 1, "message": "not terminal"})

    with pytest.raises(OpenApiBotError, match="cancel_run"):
        await delivery(handler).cancel_run("run-1")


@pytest.mark.asyncio
async def test_send_and_wait_async_polls_until_a_baas_terminal_status():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(
                200,
                json={"code": 0, "data": {"message_id": "run-1"}},
            )
        status = "RUNNING" if len(calls) < 3 else "COMPLETED"
        return httpx.Response(
            200,
            json={"code": 0, "data": {"status": status, "result": {"content": "done"}}},
        )

    run = await delivery(handler).send_and_wait_async(
        bot_id="worker:owner",
        message="improve the stage",
        metadata={},
        timeout=1,
        poll_interval=0,
    )
    assert run["result"]["content"] == "done"
    assert calls[0] == ("POST", "/openapi/v1/messages")
    assert calls[-1] == ("GET", "/openapi/v1/messages/run-1")


def test_constructor_fails_closed_without_api_credentials():
    with pytest.raises(OpenApiBotError, match="base_url and api_key"):
        L1OpenApiBotDelivery(base_url=" ", api_key="")


@pytest.mark.asyncio
async def test_lazy_credentials_resolve_off_loop_and_refresh_without_reconstruction():
    import threading

    loop_thread = threading.get_ident()
    keys = iter(["first-key", "second-key"])
    seen = []

    def credential():
        assert threading.get_ident() != loop_thread
        return next(keys)

    def handler(request):
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json={"code": 0, "data": {"status": "RUNNING"}})

    client = L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key=credential,
        transport=httpx.MockTransport(handler),
    )
    await client.get_run("run")
    await client.get_run("run")
    assert seen == ["Bearer first-key", "Bearer second-key"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        "Bearer private-value",
        "private-value\n",
        "private-value\x00",
        "private-value\u2603",
        None,
    ],
)
async def test_invalid_lazy_credentials_never_reach_transport_or_error_text(value):
    requests = []
    client = L1OpenApiBotDelivery(
        base_url="https://baas.example",
        api_key=lambda: value,
        transport=httpx.MockTransport(lambda request: requests.append(request)),
    )
    with pytest.raises(OpenApiBotError, match="bare token") as caught:
        await client.get_run("run")
    assert requests == []
    assert "private-value" not in str(caught.value)


@pytest.mark.asyncio
async def test_continuation_forwards_old_session_with_new_key_and_readable_text():
    def handler(request):
        assert request.url.path == "/openapi/v1/messages"
        body = json.loads(request.content)
        assert body["bot_id"] == "worker:owner"
        assert body["message_id"] == "stage-execution:next"
        assert body["metadata"]["session_id"] == "original-session"
        assert body["metadata"]["sender_options"]["from"] == "owner"
        assert (
            body["message"]
            == "继续在当前会话中优化本阶段任务。\nStage d2：本阶段调整优化要求：\n补充边界测试"
        )
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "message_id": "stage-execution:next",
                    "session_id": "original-session",
                },
            },
        )

    result = await delivery(handler).send_message(
        bot_id="worker:owner",
        message="继续在当前会话中优化本阶段任务。\nStage d2：本阶段调整优化要求：\n补充边界测试",
        metadata={
            "sender_options": {"from": "owner"},
            "session_id": "original-session",
        },
        message_id="stage-execution:next",
    )
    assert result.session_id == "original-session"
    assert result.run_id == "stage-execution:next"


@pytest.mark.asyncio
async def test_stage_dispatch_reserves_fresh_message_ids_for_independent_sends():
    from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
        ActorContext,
    )
    from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
        AgentRef,
        PrincipalRef,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.openapi_rollout_execution import (
        OpenApiRolloutExecution,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ExecutionIdentity,
    )

    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        assert "session_id" not in body["metadata"]
        run_id = body["message_id"]
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "message_id": run_id,
                    "session_id": f"user:owner:session:{run_id}:agent:worker",
                },
            },
        )

    execution = OpenApiRolloutExecution(
        delivery(handler),
        SimpleNamespace(
            resolve=lambda *args: ExecutionIdentity("worker", "owner", "online")
        ),
        SimpleNamespace(),
    )
    context = ActorContext(PrincipalRef("human", "owner"), "test")
    args = (
        "openapi-bot/v1",
        AgentRef("bot", "worker"),
        "do the task",
        "stage-execution:93",
        context,
    )
    first = await execution.start(*args)
    second = await execution.start(*args)

    assert requests[0]["metadata"] == requests[1]["metadata"]
    assert requests[0]["message_id"] != requests[1]["message_id"]
    assert requests[0]["metadata"]["product_stage_attempt"] == "stage-execution:93"
    assert first.run_id != second.run_id
    assert first.session_id != second.session_id
    assert UUID(first.run_id).version == UUID(second.run_id).version == 4


@pytest.mark.asyncio
async def test_bot_dispatch_logs_api_duration_and_safe_correlation(caplog, monkeypatch):
    import logging
    from agentclaw.community.core.task.context_collab import runtime_logging

    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(runtime_logging, "monotonic", lambda: clock.now)

    async def handler(request):
        clock.now += 0.25
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {"message_id": "run-1", "session_id": "session-1"},
            },
        )

    with caplog.at_level(logging.INFO, logger="start"):
        result = await delivery(handler).send_message(
            bot_id="worker:owner",
            message="private task body",
            metadata={
                "product_collet_id": 17,
                "product_stage_attempt": "stage-execution:42",
            },
        )
    assert result.run_id == "run-1"
    records = [
        r
        for r in caplog.records
        if "L1OpenApiBotDelivery.send_message" in r.getMessage()
    ]
    assert len(records) == 2
    returned = records[-1].getMessage()
    assert "state=returned elapsed_ms=250" in returned
    assert (
        '"collet_id": 17' in returned and '"attempt": "stage-execution:42"' in returned
    )
    assert not any(
        "private task body" in r.getMessage() or "secret-key" in r.getMessage()
        for r in caplog.records
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure,expected_reason",
    [
        ("http", "error_reason=BaaS Open-API server error: 503"),
        ("transport", "error_reason=BaaS Open-API transport failed: ReadTimeout"),
        ("business", "error_reason=send_message was rejected by BaaS (code=1)"),
        ("invalid_json", "error_reason=BaaS Open-API response is not valid JSON"),
        ("missing_run", "error_reason=Bot delivery returned no run/message id"),
    ],
)
async def test_bot_dispatch_failure_logs_reason_prefix_and_duration_without_payload(
    caplog, failure, expected_reason, monkeypatch
):
    import logging
    from unittest.mock import AsyncMock
    from agentclaw.community.core.task.context_collab.l1_interoperate_deliver import (
        openapi_bot_delivery,
    )

    monkeypatch.setattr(openapi_bot_delivery.asyncio, "sleep", AsyncMock())

    def handler(request):
        if failure == "transport":
            raise httpx.ReadTimeout("private transport detail", request=request)
        if failure == "http":
            return httpx.Response(503, text="private server failure")
        if failure == "business":
            return httpx.Response(200, json={"code": 1, "message": "private rejection"})
        if failure == "invalid_json":
            return httpx.Response(200, text="private malformed response")
        return httpx.Response(200, json={"code": 0, "data": {}})

    with caplog.at_level(logging.ERROR, logger="start"), pytest.raises(OpenApiBotError):
        await delivery(handler).send_message(
            bot_id="worker:owner", message="private prompt", metadata={}
        )
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 5  # Four send failures and the final boundary error.
    for index, record in enumerate(errors[:-1], start=1):
        message = record.getMessage()
        assert message.startswith(
            "CONTEXT_COLLAB_ERROR, l1.openapi_bot.delivery.failed"
        )
        assert f"attempt={index} max_attempts=4" in message
        assert f"retrying={index < 4}" in message
        assert expected_reason in message
    assert (
        errors[-1]
        .getMessage()
        .startswith("CONTEXT_COLLAB_ERROR, L1OpenApiBotDelivery.send_message")
    )
    assert "state=failed" in errors[-1].getMessage()
    assert expected_reason in errors[-1].getMessage()
    for record in errors:
        message = record.getMessage()
        assert "elapsed_ms=" in message
        assert "error_type=OpenApiBotError" in message and "error_site=" in message
        assert "private" not in message and "secret-key" not in message
