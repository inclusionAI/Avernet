"""Unit tests for the public-API response/envelope helper (Track B, Task 1)."""

from __future__ import annotations

import logging
import json

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from agentclaw.community.adapters.http.openapi_v1.contracts import (
    CODE_ACCEPTED,
    CODE_CREATED,
    CODE_OK,
)
from agentclaw.community.adapters.http.openapi_v1.responses import (
    ClusterMismatchError,
    accepted,
    created,
    deleted,
    envelope,
    envelope_errors,
    page,
)
from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceConnectionUnavailableError,
    DeviceOfflineError,
)
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
    BotPermissionError,
)
from agentclaw.community.core.caller_identity.contracts import (
    CallerIdentityNotFoundError,
    CallerIdentityReadOnlyError,
    CallerLockEpochError,
    CallerMcpSyncError,
)
from agentclaw.community.core.skill_center.errors import (
    LocalSkillEditBusyError,
    LocalSkillEditLockUnavailableError,
    LocalSkillLayoutRollbackError,
)
from agentclaw.community.core.task.todos.errors import TodoCancelForbiddenError


class _BotUpdate(BaseModel):
    """Body model for the end-to-end route below.

    Module level on purpose: ``from __future__ import annotations`` makes the
    handler's annotations strings, and FastAPI resolves them against the
    function's *globals*.
    """

    bot_name: str
    api_token: str = "s3cret"


class _HeaderGroups(BaseModel):
    params: list[dict[str, object]]


def _request(trace_id: str | None = "trace-123") -> Request:
    """A minimal ASGI request; ``trace_id`` on state unless explicitly omitted."""
    state: dict[str, object] = {}
    if trace_id is not None:
        state["trace_id"] = trace_id
    return Request({"type": "http", "state": state})


def test_envelope_success_fields():
    env = envelope({"x": 1}, _request())
    assert env.code == CODE_OK
    assert env.message == "OK"
    assert env.data == {"x": 1}
    assert env.request_id == "trace-123"


def test_envelope_trace_id_falls_back_to_empty():
    assert envelope(None, _request(trace_id=None)).request_id == ""


def test_page_wraps_items_and_total():
    env = page(7, [{"id": "a"}], _request())
    assert env.code == CODE_OK
    assert env.data.total == 7
    assert env.data.items == [{"id": "a"}]


def test_created_and_accepted_and_deleted_codes():
    assert created({"id": "a"}, _request()).code == CODE_CREATED
    assert accepted({"id": "a"}, _request()).code == CODE_ACCEPTED
    del_env = deleted(_request())
    assert del_env.data.deleted is True
    assert del_env.code == CODE_OK


@pytest.mark.asyncio
async def test_envelope_errors_maps_domain_error():
    @envelope_errors
    async def handler(request: Request):
        raise BotNotFoundError("no such bot")

    resp = await handler(request=_request())
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 404
    # Body carries the enveloped error: null data, 6-digit code, trace id, and a
    # FIXED message (never the raw exception text — no internal leak).
    import json

    body = json.loads(bytes(resp.body))
    assert body["code"] == 404000
    assert body["data"] is None
    assert body["message"] == "Not found"
    assert body["request_id"] == "trace-123"


@pytest.mark.asyncio
async def test_envelope_errors_maps_todo_cancel_forbidden_to_403():
    @envelope_errors
    async def handler(request: Request):
        raise TodoCancelForbiddenError("not the owner")

    resp = await handler(request=_request())
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 403
    body = json.loads(bytes(resp.body))
    assert body["code"] == 403000
    assert body["message"] == "Forbidden"
    assert body["data"] is None


@pytest.mark.asyncio
async def test_device_offline_error_returns_502_with_distinct_message():
    """Offline is a downstream 502 with a distinct, safe message."""
    import json

    @envelope_errors
    async def handler(request: Request):
        raise DeviceOfflineError("No active device for binding=1390508")

    resp = await handler(request=_request())
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 502
    body = json.loads(bytes(resp.body))
    assert body["code"] == 502000
    assert body["message"] == "Bot device is offline"
    assert body["data"] is None


@pytest.mark.asyncio
async def test_device_connection_unavailable_error_returns_502_distinct_message():
    """DeviceConnectionUnavailableError → 502 with distinct message."""
    import json

    @envelope_errors
    async def handler(request: Request):
        raise DeviceConnectionUnavailableError("transient failure")

    resp = await handler(request=_request())
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 502
    body = json.loads(bytes(resp.body))
    assert body["message"] == "Device connection temporarily unavailable"
    assert body["data"] is None


@pytest.mark.asyncio
async def test_conn_info_build_error_keeps_502():
    """Generic ConnInfoBuildError still → 502 (subclass ordering does not break base)."""
    import json

    @envelope_errors
    async def handler(request: Request):
        raise ConnInfoBuildError("unknown baas failure")

    resp = await handler(request=_request())
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 502
    body = json.loads(bytes(resp.body))
    assert body["message"] == "Device service error"
    assert body["data"] is None


@pytest.mark.asyncio
async def test_not_found_and_permission_errors_are_indistinguishable():
    """The 404-masking guarantee: differing internal text must not leak."""
    import json

    @envelope_errors
    async def not_found(request: Request):
        raise BotNotFoundError("Bot not found: b-123")

    @envelope_errors
    async def permission(request: Request):
        raise BotPermissionError("架构师 Bot 不存在或非本人所有: b-123")

    nf = await not_found(request=_request())
    perm = await permission(request=_request())
    assert nf.status_code == perm.status_code == 404
    # Byte-for-byte identical bodies — a caller cannot tell the two cases apart.
    assert json.loads(bytes(nf.body)) == json.loads(bytes(perm.body))
    assert "b-123" not in json.loads(bytes(perm.body))["message"]


@pytest.mark.asyncio
async def test_envelope_errors_maps_cluster_mismatch_to_400():
    @envelope_errors
    async def handler(request: Request):
        raise ClusterMismatchError("engine/cluster mismatch")

    resp = await handler(request=_request())
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_envelope_errors_passes_through_unmapped():
    @envelope_errors
    async def handler(request: Request):
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await handler(request=_request())


# ── Diagnostics: every converted failure leaves a log record ─────────────────
# The public response carries a fixed message, so without these the only trace
# of a mapped failure is the status code on the access log.


@pytest.mark.asyncio
async def test_mapped_error_is_logged_with_traceback_and_params(caplog):
    @envelope_errors
    async def handler(bot_id: str, request: Request, page: int):
        raise BotNotFoundError("Bot not found: b-123")

    with caplog.at_level(logging.DEBUG):
        resp = await handler("b-123", request=_request(), page=2)

    assert resp.status_code == 404
    record = caplog.records[-1]
    assert record.levelno == logging.WARNING, "4xx is the caller's fault"
    assert record.exc_info is not None, "the raise site must be recoverable"
    message = record.getMessage()
    assert "BotNotFoundError" in message
    # The internal text is kept OUT of the response but must appear in the log —
    # that asymmetry is the entire point of this path.
    assert "Bot not found: b-123" in message
    assert "bot_id='b-123'" in message and "page=2" in message


@pytest.mark.asyncio
async def test_mapped_5xx_is_logged_at_error_level(caplog):
    from agentclaw.community.core.bot_management.services.bot_service import (
        BotServiceError,
    )

    @envelope_errors
    async def handler(request: Request):
        raise BotServiceError("device provisioning failed")

    with caplog.at_level(logging.DEBUG):
        resp = await handler(request=_request())

    assert resp.status_code == 500
    assert caplog.records[-1].levelno == logging.ERROR


@pytest.mark.asyncio
async def test_retained_creation_error_exposes_retry_bot_id():
    from agentclaw.community.core.bot_management.errors import (
        BotCreationRetainedError,
    )

    @envelope_errors
    async def handler(request: Request):
        raise BotCreationRetainedError(
            bot_id="bot-retry-1",
            message="device allocation failed",
        )

    resp = await handler(request=_request())

    assert resp.status_code == 500
    payload = json.loads(resp.body)
    assert payload["message"] == "Bot creation retained for retry"
    assert payload["data"] == {"bot_id": "bot-retry-1", "retryable": True}


@pytest.mark.asyncio
async def test_unmapped_error_stashes_params_for_the_app_handler():
    """An unmapped error is answered by ``app.py``, far past the frame that knew
    the arguments — so the decorator leaves them on the request."""
    from agentclaw.community.adapters.http.error_logging import recall_call_params

    request = _request()

    @envelope_errors
    async def handler(bot_id: str, request: Request):
        raise ValueError("boom")

    with pytest.raises(ValueError):
        await handler("b-9", request=request)

    assert recall_call_params(request) == {"bot_id": "b-9"}


@pytest.mark.asyncio
async def test_credential_named_body_redacts_nested_value_for_all_errors(caplog):
    from agentclaw.community.adapters.http.error_logging import (
        REDACTED,
        recall_call_params,
    )
    from agentclaw.community.core.mcp.errors import McpConfigValueError

    sentinel = "Bearer TEST_HEADER_CREDENTIAL"
    body = _HeaderGroups(params=[{"key": "Authorization", "value": sentinel, "bots": []}])

    @envelope_errors
    async def mapped(server_code: str, credential_body: _HeaderGroups, request: Request):
        raise McpConfigValueError("invalid endpoint")

    mapped_request = _request()
    with caplog.at_level(logging.DEBUG):
        response = await mapped("mcp.weather", body, mapped_request)
    assert response.status_code == 400
    assert sentinel not in caplog.text
    assert recall_call_params(mapped_request) == {
        "server_code": "mcp.weather", "credential_body": REDACTED
    }

    @envelope_errors
    async def unmapped(server_code: str, credential_body: _HeaderGroups, request: Request):
        raise RuntimeError("unmapped failure")

    unmapped_request = _request()
    with pytest.raises(RuntimeError, match="unmapped failure"):
        await unmapped("mcp.weather", body, unmapped_request)
    assert recall_call_params(unmapped_request) == {
        "server_code": "mcp.weather", "credential_body": REDACTED
    }


def test_end_to_end_through_a_real_route(caplog):
    """The whole chain over a served request: body, path param, route template.

    The unit tests above call the wrapped handler directly; this one proves the
    same line comes out when FastAPI does the calling, including the route
    *template* that groups occurrences of one failure across different ids.
    """
    import json

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/openapi/v1/bots/{bot_id}")
    @envelope_errors
    async def update_bot(bot_id: str, body: _BotUpdate, request: Request):
        raise BotNotFoundError(f"Bot not found: {bot_id}")

    with caplog.at_level(logging.DEBUG):
        resp = TestClient(app).post("/openapi/v1/bots/b-42", json={"bot_name": "alpha"})

    assert resp.status_code == 404
    assert json.loads(resp.content)["message"] == "Not found"

    # Not ``records[-1]``: the test client's own httpx logger also records here.
    record = next(r for r in caplog.records if "[Public 404]" in r.getMessage())
    message = record.getMessage()
    assert "POST /openapi/v1/bots/b-42" in message
    assert "route=/openapi/v1/bots/{bot_id}" in message
    assert "bot_id='b-42'" in message
    assert "'bot_name': 'alpha'" in message
    # The body's credential field is named, never valued.
    assert "s3cret" not in message
    assert record.exc_info is not None


@pytest.mark.asyncio
async def test_successful_request_logs_nothing_and_captures_nothing(caplog):
    from agentclaw.community.adapters.http.error_logging import recall_call_params

    request = _request()

    @envelope_errors
    async def handler(bot_id: str, request: Request):
        return envelope({"bot_id": bot_id}, request)

    with caplog.at_level(logging.DEBUG):
        await handler("b-1", request=request)

    assert caplog.records == []
    assert recall_call_params(request) == {}


# ── Envelope shape (Track C) ─────────────────────────────────────────────────


def test_envelope_has_exactly_the_four_documented_fields():
    """Regression guard: the success envelope stays four keys.

    A ``warning`` field was added here and then removed. Across both OSS engines
    the only *limited* capability this public surface can reach is
    ``SESSION_CREATE`` on claude_code, whose caveat describes how the session key
    is established rather than a degraded result — so the field would have been
    permanently empty on 15 of 16 engine-runtime endpoints and on all six other
    categories. Engine caveats are logged server-side in
    ``core/engine_runtime/relay.py``; the engine-capabilities endpoint is where a
    caller discovers which capabilities its bot serves with a limitation.
    """
    from agentclaw.community.adapters.http.openapi_v1.contracts import Envelope

    assert set(Envelope.model_fields) == {"code", "message", "data", "request_id"}
    assert set(envelope({"x": 1}, _request()).model_dump()) == set(
        Envelope.model_fields
    )


def test_501_and_504_are_scoped_to_the_engine_runtime_groups():
    """Only the engine-runtime routes can return these, so only they document them.

    ``ERROR_RESPONSES`` is applied surface-wide in ``build_public_router`` and
    ``test_openapi_error_schema`` asserts every operation documents every status
    in it. Putting 501/504 there would make the six already-shipped categories
    advertise failures they cannot produce.
    """
    from agentclaw.community.adapters.http.openapi_v1.contracts import (
        ENGINE_RUNTIME_ERROR_RESPONSES,
        ERROR_RESPONSES,
        ErrorEnvelope,
    )

    for status in (501, 504):
        assert status not in ERROR_RESPONSES, (
            f"{status} must not be surface-wide — shipped categories cannot return it"
        )
        assert ENGINE_RUNTIME_ERROR_RESPONSES[status]["model"] is ErrorEnvelope

    # The per-group dict is a superset: engine-runtime routes still document
    # everything the rest of the surface does.
    assert set(ERROR_RESPONSES) <= set(ENGINE_RUNTIME_ERROR_RESPONSES)


def test_error_body_matches_the_documented_error_model():
    """Failure bodies serialise ``ErrorEnvelope``, the model ``ERROR_RESPONSES``
    actually documents, rather than ``Envelope``."""
    import json

    from agentclaw.community.adapters.http.openapi_v1.contracts import ErrorEnvelope
    from agentclaw.community.adapters.http.openapi_v1.responses import error_response

    resp = error_response(404, "Not found", _request())
    body = json.loads(bytes(resp.body))
    assert set(body) == set(ErrorEnvelope.model_fields)


# ── Engine-runtime error mapping (Track C, Task 6) ────────────────────────────


def _lookup(exc: Exception) -> tuple[int, str]:
    """Resolve exactly as ``envelope_errors`` does: first isinstance wins."""
    from agentclaw.community.adapters.http.openapi_v1.responses import ENVELOPE_ERRORS

    for error_type, mapped in ENVELOPE_ERRORS.items():
        if isinstance(exc, error_type):
            return mapped
    raise AssertionError(f"{type(exc).__name__} is unmapped")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (LocalSkillEditBusyError(), (409, "Another Skill update is in progress")),
        (
            LocalSkillLayoutRollbackError(),
            (409, "Skill layout rollback is in progress"),
        ),
        (
            LocalSkillEditLockUnavailableError(),
            (503, "Skill update service is temporarily unavailable"),
        ),
    ],
)
def test_local_skill_edit_errors_have_distinct_public_responses(error, expected):
    assert _lookup(error) == expected


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (CallerIdentityNotFoundError(), (404, "Not found")),
        (
            CallerIdentityReadOnlyError(),
            (409, "Caller identity configuration is read-only"),
        ),
        (CallerLockEpochError(), (423, "Edit lock required")),
        (
            CallerMcpSyncError(),
            (502, "Caller identity synchronization failed"),
        ),
    ],
)
def test_caller_identity_errors_have_stable_public_responses(error, expected):
    assert _lookup(error) == expected


@pytest.mark.parametrize(
    ("exc_name", "expected_status"),
    [
        ("EngineBotTypeNotSupportedError", 501),
        ("EngineCapabilityUnsupportedError", 501),
        ("EngineDeviceNotReadyError", 409),
        ("EngineStageReadOnlyError", 409),
        ("EngineResourceNotFoundError", 404),
        ("EngineUpstreamError", 502),
    ],
)
def test_engine_runtime_errors_map_to_their_own_status(exc_name, expected_status):
    """Each leaf resolves to itself, not to a base listed later."""
    import agentclaw.community.core.engine_runtime.errors as errs

    status, _ = _lookup(getattr(errs, exc_name)("boom"))
    assert status == expected_status


def test_engine_runtime_409s_do_not_share_a_message():
    """Status alone cannot tell them apart, so the message has to.

    Several engine-runtime errors answer 409 and mean different things: retry
    (device not ready), publish something (stage not live), stop (stage
    read-only). Asserting only the status lets a copy-pasted message — the
    entries are adjacent in ``responses.py`` — pass while the caller loses the
    distinction the errors exist for.

    The set is derived from the mapping rather than listed, so a 409 added later
    is covered without editing this test. Scoped to engine-runtime: the surface
    has other 409s (startup script, local skills) whose messages are not this
    block's business.
    """
    from agentclaw.community.adapters.http.openapi_v1.responses import ENVELOPE_ERRORS
    from agentclaw.community.core.engine_runtime.errors import (
        EngineRuntimeError,
        EngineStageReadOnlyError,
    )

    # Resolved through ``_lookup``, not read out of the dict. ``envelope_errors``
    # returns on the first isinstance match in insertion order, so the entry a
    # key *holds* and the answer a caller *gets* are different questions — and
    # the second is the one this test is about.
    candidates = [
        exc
        for exc, (status, _) in ENVELOPE_ERRORS.items()
        if status == 409 and issubclass(exc, EngineRuntimeError)
    ]
    assert len(candidates) >= 3, "the engine-runtime 409s went missing"

    answers = {exc: _lookup(exc("boom")) for exc in candidates}
    assert answers[EngineStageReadOnlyError] == (
        409,
        "The requested stage is read-only",
    ), "the read-only refusal no longer resolves to its own answer"

    messages = [message for _, message in answers.values()]
    assert len(set(messages)) == len(messages), (
        f"two engine-runtime 409s resolve to one message: {sorted(messages)}"
    )


def test_engine_runtime_base_does_not_swallow_its_leaves():
    """``EngineRuntimeError`` is the base of every ``Engine*``; it is listed last.

    This is the "map the base class last" trap from the Track B gotchas, and
    Track C introduced two base/leaf pairs at once — so it is asserted, not
    trusted.

    The leaves are read off the errors module rather than listed here. A
    hand-written list is a second inventory that a new error joins only if
    someone remembers, and the cost of forgetting is silent: a leaf placed after
    its base still resolves, just to the base's 502, with a green suite.
    """
    import agentclaw.community.core.engine_runtime.errors as errs
    from agentclaw.community.adapters.http.openapi_v1.responses import ENVELOPE_ERRORS
    from agentclaw.community.core.engine_runtime.errors import EngineRuntimeError

    # The union of what the module *defines* and what it *exports*. Either alone
    # has a hole: reading only ``__all__`` misses a class defined here and left
    # out of it, and reading only ``vars`` misses one defined in a sibling module
    # and re-exported through it. Both are ways this regression actually happens.
    candidates = list(vars(errs).values()) + [
        getattr(errs, name) for name in errs.__all__
    ]
    leaves = {
        obj
        for obj in candidates
        if isinstance(obj, type)
        and obj is not EngineRuntimeError
        and issubclass(obj, EngineRuntimeError)
    }
    assert len(leaves) >= 8, "the errors module stopped carrying its leaves"

    order = list(ENVELOPE_ERRORS)
    for leaf in leaves:
        # An intermediate grouping base needs no entry of its own — its
        # subclasses carry the answers and ``EngineRuntimeError`` is the
        # fallback — so only classes with no mapped subclass must be mapped.
        if not any(
            other is not leaf and issubclass(other, leaf) and other in ENVELOPE_ERRORS
            for other in leaves
        ):
            assert leaf in ENVELOPE_ERRORS, f"{leaf.__name__} has no mapped status"

        # Every mapped ancestor, not just the root: an intermediate base listed
        # above its own subclasses would swallow them exactly as the root would.
        if leaf in ENVELOPE_ERRORS:
            for ancestor in leaf.__mro__[1:]:
                if ancestor in ENVELOPE_ERRORS:
                    assert order.index(leaf) < order.index(ancestor), (
                        f"{leaf.__name__} is listed after its ancestor "
                        f"{ancestor.__name__}, which will swallow it"
                    )


def test_transport_errors_are_siblings_and_map_independently():
    """They are NOT a hierarchy, so each needs its own entry.

    ``DeviceAdapterTimeoutError`` extends ``TimeoutError``; the other two are
    independent ``ValueError`` subclasses. Asserted because assuming a
    base/leaf relationship here would justify a wrong "fix" to the mapping
    order — and because if the transport ever *did* introduce one, the missing
    ordering rule would become a real bug this test would catch.
    """
    from agentclaw.community.plugin_api.device_adapter_transport import (
        DeviceAdapterEndpointNotFoundError,
        DeviceAdapterHTTPStatusError,
        DeviceAdapterTimeoutError,
    )

    assert not issubclass(
        DeviceAdapterEndpointNotFoundError, DeviceAdapterHTTPStatusError
    )
    assert not issubclass(
        DeviceAdapterHTTPStatusError, DeviceAdapterEndpointNotFoundError
    )
    assert not issubclass(DeviceAdapterTimeoutError, ValueError)

    assert _lookup(DeviceAdapterEndpointNotFoundError("gone"))[0] == 404
    assert _lookup(DeviceAdapterHTTPStatusError(503, "busy"))[0] == 502


def test_transport_timeout_maps_to_504():
    from agentclaw.community.plugin_api.device_adapter_transport import (
        DeviceAdapterTimeoutError,
    )

    assert _lookup(DeviceAdapterTimeoutError("slow"))[0] == 504


def test_the_two_501s_say_different_things():
    """They answer different questions and must not be merged.

    One is "your bot's engine does not offer this", which the capabilities
    endpoint can confirm; the other is "this operation is not offered for your
    bot's type", which capabilities cannot tell you.
    """
    from agentclaw.community.core.engine_runtime.errors import (
        EngineBotTypeNotSupportedError,
        EngineCapabilityUnsupportedError,
    )

    _, capability_msg = _lookup(EngineCapabilityUnsupportedError("x"))
    _, bot_type_msg = _lookup(EngineBotTypeNotSupportedError("x"))
    assert capability_msg != bot_type_msg
    assert "capabilities" in capability_msg
    assert "bot type" in bot_type_msg


def test_engine_not_found_is_byte_identical_to_the_other_404s():
    """Otherwise a caller could distinguish "gone" from "not yours"."""
    from agentclaw.community.core.bot_management.services.bot_service import (
        BotNotFoundError,
    )
    from agentclaw.community.core.engine_runtime.errors import (
        EngineResourceNotFoundError,
    )

    assert _lookup(EngineResourceNotFoundError("x")) == _lookup(BotNotFoundError("y"))


def test_engine_runtime_messages_are_fixed_not_exception_text():
    """No engine-side detail may reach an external caller."""
    import agentclaw.community.core.engine_runtime.errors as errs

    leak = "sandbox-7f3a at 10.0.0.4:20003 token=abc"
    for name in (
        "EngineBotTypeNotSupportedError",
        "EngineCapabilityUnsupportedError",
        "EngineDeviceNotReadyError",
        "EngineResourceNotFoundError",
        "EngineUpstreamError",
    ):
        _, message = _lookup(getattr(errs, name)(leak))
        assert leak not in message
        assert message.isascii(), f"{name}: public messages are always English"


# ── MCP category error mappings (Track B mcp, Task 6) ───────────────


@pytest.mark.asyncio
async def test_mcp_errors_map_to_status_and_fixed_message():
    """Every MCP domain error round-trips to its status + fixed public message."""
    import json

    from agentclaw.community.core.mcp.errors import (
        McpConfigValueError,
        McpHeadersInvalidError,
        McpMarketUnavailableError,
        McpServerNotFoundError,
        McpSyncFailedError,
    )

    cases = [
        # Internal-language / identifier-bearing text that must NOT leak.
        (McpServerNotFoundError("mcp.secret.server"), 404, "Not found"),
        (McpHeadersInvalidError("Header 键不能为空"), 400, "Invalid MCP headers"),
        (
            McpConfigValueError("endpoint_env must be PROD or PRE"),
            400,
            "Invalid MCP configuration",
        ),
        (McpSyncFailedError("bot b-123 device down"), 502, "Device sync failed"),
        (McpMarketUnavailableError("upstream 500"), 502, "MCP service error"),
    ]
    for exc, status, message in cases:

        @envelope_errors
        async def handler(request: Request, _exc=exc):
            raise _exc

        resp = await handler(request=_request())
        assert resp.status_code == status
        body = json.loads(bytes(resp.body))
        assert body["message"] == message
        assert body["code"] == status * 1000
        assert body["data"] is None
        # The raw exception text (identifiers / Chinese) never reaches the caller.
        assert str(exc) not in body["message"]


@pytest.mark.asyncio
async def test_platform_default_mcp_direct_conflict_has_a_stable_public_error():
    import json

    from agentclaw.community.core.skill_center.errors import (
        SkillSetControlPlaneConflictError,
    )

    @envelope_errors
    async def handler(request: Request):
        raise SkillSetControlPlaneConflictError(
            "RESOURCE_MANAGED_BY_PLATFORM_POLICY"
        )

    response = await handler(request=_request())
    body = json.loads(bytes(response.body))

    assert response.status_code == 409
    assert body["code"] == 409210
    assert body["message"] == "Resource is managed by the platform Default policy"


@pytest.mark.asyncio
async def test_skill_set_state_race_has_a_retryable_public_conflict():
    import json

    from agentclaw.community.core.skill_center.errors import SkillSetControlPlaneConflictError

    @envelope_errors
    async def handler(request: Request):
        raise SkillSetControlPlaneConflictError("SKILL_SET_STATE_CHANGED_RETRY")

    response = await handler(request=_request())
    body = json.loads(bytes(response.body))
    assert response.status_code == 409
    assert body["code"] == 409211
    assert body["message"] == "SkillSet state changed; retry the request"


@pytest.mark.asyncio
async def test_mcp_not_found_is_indistinguishable_from_bots_not_found():
    """A missing MCP server and a masked bot 404 answer byte-identical bodies."""
    import json

    from agentclaw.community.core.mcp.errors import McpServerNotFoundError

    @envelope_errors
    async def mcp_missing(request: Request):
        raise McpServerNotFoundError("mcp.x")

    @envelope_errors
    async def bot_missing(request: Request):
        raise BotNotFoundError("Bot not found: b-1")

    a = await mcp_missing(request=_request())
    b = await bot_missing(request=_request())
    assert a.status_code == b.status_code == 404
    assert json.loads(bytes(a.body)) == json.loads(bytes(b.body))


@pytest.mark.asyncio
async def test_skill_center_team_create_error_has_stable_space_contract():
    import json

    from agentclaw.community.adapters.http.openapi_v1.errors_space import (
        SpaceErrorCode,
        SpacePublicErrorMessage,
    )
    from agentclaw.community.plugin_api.skill_center_client import (
        SkillCenterTeamCreateError,
    )

    @envelope_errors
    async def handler(request: Request):
        raise SkillCenterTeamCreateError("private SC diagnostics")

    response = await handler(request=_request())
    body = json.loads(bytes(response.body))

    assert response.status_code == 502
    assert body["code"] == SpaceErrorCode.SKILL_CENTER_TEAM_CREATE_FAILED
    assert body["message"] == SpacePublicErrorMessage.SKILL_CENTER_TEAM_CREATE_FAILED
    assert "private SC diagnostics" not in body["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error_type", "status", "code", "message"),
    [
        ("WorkOrderInvalidReasonError", 400, 400201, "Invalid application reason"),
        ("WorkOrderInvalidRemarkError", 400, 400202, "Invalid review remark"),
        ("WorkOrderAccessDeniedError", 403, 403201, "Forbidden"),
        ("WorkOrderNotFoundError", 404, 404201, "Not found"),
        ("WorkOrderNotificationNotFoundError", 404, 404202, "Not found"),
        (
            "WorkOrderAlreadyPendingError",
            409,
            409201,
            "A pending application already exists",
        ),
        (
            "WorkOrderAlreadyProcessedError",
            409,
            409202,
            "The work order has already been processed",
        ),
        (
            "WorkOrderApplicantAlreadyMemberError",
            409,
            409203,
            "Applicant is already a space member",
        ),
        ("WorkOrderNoReviewerError", 409, 409204, "The space has no available approver"),
        (
            "WorkOrderJoinNotAllowedError",
            409,
            409205,
            "The space does not accept join requests",
        ),
    ],
)
async def test_work_order_errors_have_stable_codes_and_fixed_messages(
    error_type, status, code, message
):
    import json

    from agentclaw.community.core.work_orders import errors

    private_detail = "private work-order id and database diagnostics"

    @envelope_errors
    async def handler(request: Request):
        raise getattr(errors, error_type)(private_detail)

    response = await handler(request=_request())
    body = json.loads(bytes(response.body))

    assert response.status_code == status
    assert body["code"] == code
    assert body["message"] == message
    assert body["data"] is None
    assert private_detail not in body["message"]


@pytest.mark.asyncio
async def test_context_collab_version_conflict_409_exposes_reason_discriminant():
    """The context collab 409 carries the closed-set ``data.reason`` discriminant.

    The stage handoff instructions tell executors to branch on this field when a
    report comes back 409 — retry / stop / notify scheduling — so the field must
    ride in the public body for every classified raise site, and the message must
    stay the fixed mapping phrase with no raise-site text leaked.
    """
    import json

    from agentclaw.community.adapters.http.openapi_v1.errors_payloads import error_data
    from agentclaw.community.core.task.context_collab.errors import (
        VERSION_CONFLICT_REASONS,
        ContextCollabVersionConflict,
    )

    assert error_data(ContextCollabVersionConflict("runtime revision conflict")) == {
        "reason": "revision_conflict"
    }

    for reason in sorted(VERSION_CONFLICT_REASONS):
        message = {
            "revision_conflict": "runtime revision conflict",
            "terminal_stage": "stage is stopped, historical or already terminal",
            "terminal_controller": "controller is terminal",
            "historical_candidate": "candidate is historical, revoked or outside this generation",
            "allocation_missing": "run failure requires an actual allocation",
        }[reason]

        @envelope_errors
        async def handler(request: Request):
            raise ContextCollabVersionConflict(message, reason=reason)

        response = await handler(request=_request())
        body = json.loads(bytes(response.body))

        assert response.status_code == 409
        assert body["code"] == 409000
        assert body["message"] == "Context version conflict"
        assert body["data"] == {"reason": reason}
        assert message not in body["message"]


def test_context_collab_version_conflict_reason_is_a_closed_set():
    """Only the documented reasons exist; anything else is a server bug."""
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabVersionConflict,
    )

    assert ContextCollabVersionConflict("runtime revision conflict").reason == (
        "revision_conflict"
    )
    with pytest.raises(ValueError, match="unknown version conflict reason"):
        ContextCollabVersionConflict("mislabeled conflict", reason="not-a-known-reason")


def test_task_conflict_subclass_preset_reason_survives_base_constructor():
    """A subclass-preset reason must survive the base constructor.

    The dev task bridge subclasses (``ContextCollabTaskConflict``) preset an
    enum ``self.reason`` before ``super().__init__`` and the public 409 body
    publishes ``exc.reason.value``. Re-defaulting ``reason`` in the merged
    base constructor used to replace the enum with a plain str, turning every
    such 409 into an AttributeError 500 (the P1 class regression), so the
    base must leave any subclass-preset reason untouched.
    """
    from agentclaw.community.adapters.http.openapi_v1.errors_payloads import (
        error_data,
    )
    from agentclaw.community.core.task.context_collab.errors import (
        ContextCollabTaskValidationError,
        ContextCollabTaskConflict,
        TaskRejectionReason,
    )

    conflict = ContextCollabTaskConflict(TaskRejectionReason.RELAY_DECISION_REQUIRED)
    assert conflict.reason is TaskRejectionReason.RELAY_DECISION_REQUIRED
    assert conflict.collab_reason == "relay_decision_required"
    assert error_data(conflict) == {"reason": "relay_decision_required"}

    invalid = ContextCollabTaskValidationError(
        TaskRejectionReason.EXECUTION_ALREADY_TERMINAL
    )
    assert invalid.reason is TaskRejectionReason.EXECUTION_ALREADY_TERMINAL
    assert error_data(invalid) == {"reason": "execution_already_terminal"}
