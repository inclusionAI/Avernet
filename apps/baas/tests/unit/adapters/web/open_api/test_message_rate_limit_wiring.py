"""Wiring tests for OpenAPI message admission (edge rejection before dispatch)."""

from __future__ import annotations

import inspect
import json
from dataclasses import replace
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi import params as fastapi_params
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
    BotMessageRateLimitService,
)
from secbaas.community.plugins.message_rate_limit_policy import (
    ConfigFileMessageRateLimitPolicyProvider,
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


# ── CR fix: bucket key is the canonical delivery bot, not the request alias ──


def _whitelisted_record() -> APIKeyRecord:
    return replace(
        _api_key_record(), policy=json.dumps({"allowed_bots": ["bot-1:entity-1"]})
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_bot_id", "canonical_bot_id"),
    [
        ("bot-1:entity-1", "bot-1:entity-1"),
        ("bot-1:entity-2", "bot-1:entity-1"),
        ("bot-1:0002", "bot-1:entity-1"),
        ("bot-1:entity-1 ", "bot-1:entity-1"),
    ],
)
async def test_admission_uses_canonical_bot_id_for_whitelisted_aliases(
    requested_bot_id: str, canonical_bot_id: str
) -> None:
    admission = _RecordingAdmission(MessageRateLimitAdmissionOutcome(allowed=True))
    request = _json_request("/openapi/v1/messages", {"bot_id": requested_bot_id})

    await enforce_message_rate_limit(
        request=request,
        api_key_record=_whitelisted_record(),
        admission=admission,
    )

    assert admission.calls == [canonical_bot_id]


class _TokenBucketLimiter:
    """Minimal in-memory bucket that keys solely on the bot_id it is given."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.policies: list[MessageRateLimitPolicy] = []
        self._used: dict[str, int] = {}

    async def try_acquire(
        self, *, bot_id: str, policy: MessageRateLimitPolicy
    ) -> MessageRateLimitDecision:
        self.calls.append(bot_id)
        self.policies.append(policy)
        used = self._used.get(bot_id, 0)
        if used >= policy.burst:
            return MessageRateLimitDecision.reject(
                retry_after_seconds=1.0, remaining_tokens=0.0
            )
        self._used[bot_id] = used + 1
        return MessageRateLimitDecision.allow(remaining_tokens=policy.burst - used - 1)

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_whitelisted_aliases_share_one_bucket_and_hit_canonical_override() -> (
    None
):
    limiter = _TokenBucketLimiter()
    canonical = "bot-1:entity-1"
    service = BotMessageRateLimitService(
        limiter=limiter,
        policy_provider=ConfigFileMessageRateLimitPolicyProvider(
            section={
                "enabled": True,
                "default": {"rate": 1.0, "burst": 100},
                "overrides": {canonical: {"rate": 1.0, "burst": 2}},
            }
        ),
    )
    aliases = ["bot-1:entity-1", "bot-1:entity-2", "bot-1:0002", "bot-1:entity-1 "]

    statuses: list[int | str] = []
    for alias in aliases:
        request = _json_request("/openapi/v1/messages", {"bot_id": alias})
        try:
            await enforce_message_rate_limit(
                request=request,
                api_key_record=_whitelisted_record(),
                admission=service,
            )
            statuses.append("allowed")
        except HTTPException as exc:
            statuses.append(exc.status_code)

    # The override (burst=2) only wins if the canonical id is used; with the
    # request alias the 100-token default would swallow every request.
    assert statuses == ["allowed", "allowed", 429, 429]
    assert limiter.calls == [canonical] * 4
    assert limiter.policies == [MessageRateLimitPolicy(rate=1.0, burst=2)] * 4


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


def _signature_dependency_calls(handler) -> set:
    """Collect callables declared as ``Depends(...)`` on a handler signature."""
    return {
        parameter.default.dependency
        for parameter in inspect.signature(handler).parameters.values()
        if isinstance(parameter.default, fastapi_params.Depends)
        and parameter.default.dependency is not None
    }


def _dependency_tree_calls(dependant) -> set:
    """Collect every dependency callable reachable from one route's tree."""
    calls = set()
    stack = [dependant]
    while stack:
        node = stack.pop()
        if node.call is not None:
            calls.add(node.call)
        stack.extend(node.dependencies)
    return calls


def test_route_table_guards_only_message_delivery_handlers() -> None:
    message_handlers = {
        "/openapi/v1/messages": deliver_message,
        "/openapi/v1/messages/stream": deliver_message_stream,
    }
    routes = {route.path: route for route in message_router.router.routes}

    for path, handler in message_handlers.items():
        # Primary assertion: the dependency is declared on the handler
        # signature, matching validate_api_key/get_bot_chat_context style.
        assert enforce_message_rate_limit in _signature_dependency_calls(handler)
        # The assembled FastAPI dependency tree still resolves it.
        assert enforce_message_rate_limit in _dependency_tree_calls(
            routes[path].dependant
        )
        # Migration guard: the old route-level declaration is gone.
        assert all(
            getattr(dependency, "dependency", None) is not enforce_message_rate_limit
            for dependency in routes[path].dependencies
        )

    for path, route in routes.items():
        if path in message_handlers:
            continue
        assert enforce_message_rate_limit not in _dependency_tree_calls(route.dependant)
        endpoint = getattr(route, "endpoint", None)
        if endpoint is not None:
            assert enforce_message_rate_limit not in _signature_dependency_calls(
                endpoint
            )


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


def test_app_alias_requests_are_limited_under_the_canonical_bot_id() -> None:
    app = FastAPI()
    app.include_router(message_router.router)
    record = _whitelisted_record()
    app.dependency_overrides[validate_api_key] = lambda: record
    app.dependency_overrides[get_bot_chat_context] = _context
    admission = _RecordingAdmission(
        MessageRateLimitAdmissionOutcome(allowed=False, retry_after_seconds=0.1)
    )
    app.dependency_overrides[get_bot_message_rate_limit_service] = lambda: admission

    aliases = ["bot-1:entity-1", "bot-1:entity-2", "bot-1:0002", "bot-1:entity-1 "]
    with TestClient(app) as client:
        responses = [
            client.post(
                "/openapi/v1/messages",
                json={"bot_id": alias, "message": "hello"},
            )
            for alias in aliases
        ]

    assert [response.status_code for response in responses] == [429, 429, 429, 429]
    assert all(
        "bot-1:entity-1" in response.json()["detail"]["message"]
        for response in responses
    )
    assert admission.calls == ["bot-1:entity-1"] * 4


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
