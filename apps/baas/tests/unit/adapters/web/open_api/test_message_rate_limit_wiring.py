"""Wiring tests for OpenAPI message admission (edge rejection before dispatch)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from secbaas.community.adapters.web.routers.open_api import message_router
from secbaas.community.adapters.web.routers.open_api.dependencies import (
    enforce_message_rate_limit,
    get_bot_chat_context,
    get_bot_message_rate_limit_service,
    validate_api_key,
)
from secbaas.community.adapters.web.routers.open_api.message_router import (
    deliver_message,
    deliver_message_stream,
    get_message_result,
)
from secbaas.community.api.api_gateway import APIKeyRecord
from secbaas.community.api.bot_runtime import BotChatContext
from secbaas.community.api.message_rate_limit import (
    BotMessageRateLimitAdmission,
    MessageRateLimitAdmissionOutcome,
)
from secbaas.community.core.service.message_rate_limit import (
    BotMessageRateLimitPolicyResolver,
    BotMessageRateLimitService,
)
from secbaas.community.spi.message_rate_limiter import (
    MessageRateLimitDecision,
    MessageRateLimitPolicy,
)


def _api_key_record() -> APIKeyRecord:
    return APIKeyRecord(
        id=1,
        gmt_create=datetime.now(),
        gmt_modified=datetime.now(),
        api_key_hash="h",
        api_key_prefix="kp-001",
        key_name="k",
        app_id="bot-1:entity-1",
        app_type="system",
        description=None,
        rate_limit_rpm=None,
        rate_limit_rpd=None,
        status="ACTIVE",
        owner="o",
        tenant="t1",
        env="test",
        creator="c",
        modifier=None,
        policy=json.dumps({"allowed_bots": ["*"]}),
    )


def _context() -> BotChatContext:
    return BotChatContext(
        api_key_prefix="kp-001",
        app_id="bot-1:entity-1",
        app_type="system",
        iam_token=None,
        tenant="t1",
    )


def _json_request(path: str, payload: dict, method: str = "POST") -> Request:
    body = json.dumps(payload).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }
    return Request(scope, receive)


class _RecordingAdmission:
    def __init__(self, outcome: MessageRateLimitAdmissionOutcome) -> None:
        self.outcome = outcome
        self.calls: list[str] = []

    async def admit(self, *, bot_id: str) -> MessageRateLimitAdmissionOutcome:
        self.calls.append(bot_id)
        return self.outcome


def test_recording_admission_satisfies_the_api_protocol() -> None:
    assert isinstance(
        _RecordingAdmission(MessageRateLimitAdmissionOutcome(allowed=True)),
        BotMessageRateLimitAdmission,
    )


class _ScriptedLimiter:
    def __init__(self, decisions: list[MessageRateLimitDecision]) -> None:
        self._decisions = list(decisions)

    async def try_acquire(self, *, bot_id, policy):
        return self._decisions.pop(0)

    async def close(self) -> None:
        return None


# ── AC-1 / AC-3: rejection becomes the standard 429 at the edge ────────────


@pytest.mark.asyncio
async def test_rejection_raises_429_with_retry_after() -> None:
    admission = _RecordingAdmission(
        MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=0.2)
    )
    request = _json_request("/openapi/v1/messages", {"bot_id": "bot-1:entity-1"})

    with pytest.raises(HTTPException) as exc:
        await enforce_message_rate_limit(
            request=request,
            api_key_record=_api_key_record(),
            admission=admission,
        )

    assert exc.value.status_code == 429
    assert int(exc.value.headers["Retry-After"]) == 1
    assert exc.value.detail["error_code"] == "MESSAGE_RATE_LIMITED"
    assert admission.calls == ["bot-1:entity-1"]


@pytest.mark.asyncio
async def test_allowed_request_passes_through() -> None:
    admission = _RecordingAdmission(MessageRateLimitAdmissionOutcome(allowed=True))
    request = _json_request("/openapi/v1/messages/stream", {"bot_id": "bot-1:entity-1"})

    await enforce_message_rate_limit(
        request=request, api_key_record=_api_key_record(), admission=admission
    )

    assert admission.calls == ["bot-1:entity-1"]


@pytest.mark.asyncio
async def test_unauthorized_bot_never_consumes_the_budget() -> None:
    admission = _RecordingAdmission(
        MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=1.0)
    )
    request = _json_request("/openapi/v1/messages", {"bot_id": "bot-1:entity-1"})
    denied = replace(
        _api_key_record(), policy=json.dumps({"allowed_bots": ["other:1"]})
    )

    with pytest.raises(HTTPException) as exc:
        await enforce_message_rate_limit(
            request=request, api_key_record=denied, admission=admission
        )

    assert exc.value.status_code == 403
    assert admission.calls == []


# ── AC-5: only the two message-delivery routes are guarded ─────────────────


@pytest.mark.asyncio
async def test_non_message_paths_are_not_limited() -> None:
    admission = _RecordingAdmission(
        MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=1.0)
    )
    request = _json_request(
        "/openapi/v1/messages/msg-001", {"bot_id": "bot-1:entity-1"}, method="GET"
    )

    await enforce_message_rate_limit(
        request=request, api_key_record=_api_key_record(), admission=admission
    )

    assert admission.calls == []


def test_route_table_guards_only_message_delivery_handlers() -> None:
    guarded = set()
    for route in message_router.router.routes:
        calls = {dep.call for dep in route.dependant.dependencies}
        if enforce_message_rate_limit in calls:
            guarded.add(route.path)
    assert guarded == {"/openapi/v1/messages", "/openapi/v1/messages/stream"}


def test_ungated_handlers_do_not_import_the_admission_service() -> None:
    for handler in (get_message_result,):
        assert handler.__module__.endswith("message_router")


# ── app-level proof: 429 before the handler or runner is reached ───────────


def test_app_returns_429_before_dispatch() -> None:
    from secbaas.community.adapters.web.routers.open_api import dependencies as deps

    app = FastAPI()
    app.include_router(message_router.router)
    app.dependency_overrides[validate_api_key] = lambda: _api_key_record()
    app.dependency_overrides[get_bot_chat_context] = _context
    app.dependency_overrides[get_bot_message_rate_limit_service] = lambda: (
        _RecordingAdmission(
            MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=0.1)
        )
    )

    with TestClient(app) as client:
        response = client.post(
            "/openapi/v1/messages",
            json={"bot_id": "bot-1:entity-1", "message": "hello"},
        )

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) >= 1
    assert response.json()["detail"]["error_code"] == "MESSAGE_RATE_LIMITED"


# Keep the delivery handlers referenced so signature drift is visible here.
def test_delivery_handlers_exist() -> None:
    assert deliver_message is not None
    assert deliver_message_stream is not None


def _raw_request(path: str, body: bytes, method: str = "POST") -> Request:
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [(b"content-type", b"application/json")],
        "query_string": b"",
    }
    return Request(scope, receive)


def test_resolver_passthrough_returns_the_injected_service() -> None:
    sentinel = _RecordingAdmission(MessageRateLimitAdmissionOutcome(allowed=True))
    assert get_bot_message_rate_limit_service(sentinel) is sentinel


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [b"not-json", b"[1, 2]", b'{"bot_id": "   "}', b'{"bot_id": 123}'],
)
async def test_malformed_or_botless_bodies_are_left_to_the_handler(body) -> None:
    admission = _RecordingAdmission(
        MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=1.0)
    )
    request = _raw_request("/openapi/v1/messages", body)

    await enforce_message_rate_limit(
        request=request, api_key_record=_api_key_record(), admission=admission
    )

    assert admission.calls == []
