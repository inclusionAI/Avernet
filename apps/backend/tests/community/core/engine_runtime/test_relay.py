"""Unit tests for EngineRuntimeRelay (Track C, Task 3).

The relay is the only place Track C crosses into a device, so these cover the
five properties that must hold on every public runtime request: owner-scoped
bot resolution before any device work, single-point device resolution, engine
envelope normalisation, transport-failure translation, and the binding-status
gate that keeps a device that has not reported itself alive from being dialed.
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
)
from agentclaw.community.core.devices.services.device_context import (
    ConnInfoBuildError,
    DeviceContext,
    DeviceNotBoundError,
    DeviceOfflineError,
    UnknownProviderError,
)
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.engine_runtime.errors import (
    EngineCapabilityUnsupportedError,
    EngineDeviceNotReadyError,
    EngineResourceNotFoundError,
    EngineStageNotLiveError,
    EngineUpstreamError,
)
from agentclaw.community.core.engine_runtime.relay import EngineRuntimeRelay
from agentclaw.community.plugin_api.device_adapter_transport import (
    DeviceAdapterEndpointNotFoundError,
    DeviceAdapterHTTPStatusError,
    DeviceAdapterNotReadyError,
    DeviceAdapterTimeoutError,
)


OWNER = "owner-1"
BOT = "bot-1"


class _BotService:
    """Stands in for BotService's owner-scoped lookups."""

    def __init__(self, bots: dict[tuple[str, str], dict] | None = None) -> None:
        self._bots = bots if bots is not None else {(BOT, OWNER): {"bot_id": BOT}}
        self.calls: list[tuple[str, str]] = []
        #: ``get_bot_pk`` calls, counted separately from ``get_bot`` so a test
        #: can assert the published-stage path re-reads the key exactly once.
        self.pk_calls: list[tuple[str, str]] = []

    def get_bot_by_address(self, bot_id, user_id):
        return self.get_bot(bot_id, user_id)

    def get_bot(self, bot_id: str, user_id: str) -> dict:
        self.calls.append((bot_id, user_id))
        bot = self._bots.get((bot_id, user_id))
        if bot is None:
            raise BotNotFoundError(f"Bot not found: {bot_id}")
        # Returned rows look like real ones: the lookup key names the owner,
        # and the effective-ladder policies (gate → get_operable_…) read
        # ``owner_id`` — and for a space-granted caller, ``space_id`` — off
        # the record, off the wire parameters. Copies, so fixture dicts stay
        # as their tests wrote them.
        row = dict(bot)
        row.setdefault("owner_id", user_id)
        return row

    def get_bot_pk(self, bot_id: str, user_id: str) -> int:
        """The narrow key read the published-stage path makes.

        Mirrors the real method: same owner-scoped lookup as ``get_bot``. A row
        that is gone raises; one that carries no key answers 0, leaving the
        refusal to ``resolve_stage_bind_id`` as it was before the re-read.
        """
        self.pk_calls.append((bot_id, user_id))
        bot = self._bots.get((bot_id, user_id))
        if bot is None:
            raise BotNotFoundError(f"Bot not found: {bot_id}")
        return int(bot.get("id") or 0)


class _Resolver:
    def __init__(self, raises: Exception | None = None) -> None:
        self._raises = raises
        self.calls: list[tuple[str, str]] = []
        self.binding_calls: list[tuple[int, str, str]] = []

    def resolve_for_bot(self, bot_id, user_id, *, device_uuid=None):
        self.calls.append((bot_id, user_id))
        if self._raises is not None:
            raise self._raises
        return DeviceContext(
            provider="local",
            conn_info={"url": "http://device"},
            binding_id=1,
            bot_id=bot_id,
            user_id=user_id,
            bot_type="personal",
        )

    def resolve_for_binding_invoke(self, binding_id, operator_id, *, bot_id,
                                   device_uuid=None):
        self.binding_calls.append((binding_id, operator_id, bot_id))
        if self._raises is not None:
            raise self._raises
        return DeviceContext(
            provider="baas",
            conn_info={"bind_id": binding_id},
            binding_id=binding_id,
            bot_id=bot_id,
            user_id=operator_id,
            bot_type="service",
        )


class _PublishRecord:
    """The few ``BotPublishRecord`` fields the relay reads."""

    def __init__(self, ext, status="success", record_id=7) -> None:
        self.ext = ext
        self.status = status
        self.id = record_id


class _PublishRepo:
    """Stands in for the publish repository, keyed by ``ac_bots`` primary key.

    Keyed by pk rather than returning a single record, because "which row does
    this lookup select" is the property under test — a stub that ignores its
    key could not fail the cross-owner case.
    """

    def __init__(self, by_pk: dict[int, list] | None = None) -> None:
        self._by_pk = by_pk or {}
        self.calls: list[tuple[int, str]] = []

    def list_by_source_bot(self, source_bot_pk, env):
        self.calls.append((source_bot_pk, env))
        return list(self._by_pk.get(source_bot_pk, []))


_UNSET = object()


class _Transport:
    def __init__(self, result: object = _UNSET, raises: Exception | None = None) -> None:
        # Sentinel, not ``None``: ``None`` is itself one of the malformed bodies
        # under test, so it cannot double as "use the default".
        self._result = {"success": True, "data": {}} if result is _UNSET else result
        self._raises = raises
        self.calls: list[tuple[str, str]] = []
        self.invocations: list[dict] = []

    async def invoke(self, conn_info, method, path, body=None, params=None, *, timeout=None):
        self.calls.append((method, path))
        # Record everything: a test that only checked (method, path) would pass
        # while _invoke silently dropped body / params / timeout — and timeout is
        # what the 504 path depends on.
        self.invocations.append(
            {
                "conn_info": conn_info,
                "method": method,
                "path": path,
                "body": body,
                "params": params,
                "timeout": timeout,
            }
        )
        if self._raises is not None:
            raise self._raises
        return self._result

    async def stream(self, *a, **k):  # pragma: no cover - unused here
        raise NotImplementedError


class _Collaborators:
    """Stands in for ``CollaboratorService.get_permission_level``.

    Mirrors the real policy's shape: the owner short-circuits to OWNER before
    any lookup, everyone else gets their configured level or NONE. Calls are
    recorded so tests can assert the adjudication was keyed on the primary
    key of the row ownership was proven against.
    """

    def __init__(self, levels: dict[tuple[int, str], PermissionLevel] | None = None):
        self._levels = levels or {}
        self.calls: list[tuple[int, str, str]] = []

    def get_operable_permission_level(self, *, bot, user_id, env=None):
        # Recorded unconditionally — the owner's DB-free short-circuit lives
        # inside the real CollaboratorService, not at this boundary, and a
        # fake that skipped recording made "no lookup for the owner" a
        # tautology no regression could fail. The effective-ladder shape:
        # the gate hands the *record* (its id and owner drive the answer,
        # and the space-derived grant reads space_id off the same row).
        bot_pk = int(bot.get("id") or 0)
        owner_id = str(bot.get("owner_id") or "")
        self.calls.append((bot_pk, user_id, owner_id))
        if user_id == owner_id:
            return PermissionLevel.OWNER
        return self._levels.get((bot_pk, user_id), PermissionLevel.NONE)

    def get_explicit_permission_level(self, *, bot, user_id, env=None):
        # The configured rows ARE explicit rows: the relay's bot resolution
        # adjudicates on the explicit ladder now; both ladders read one table.
        return self.get_operable_permission_level(bot=bot, user_id=user_id, env=env)


class _BindingStatusRepo:
    """Stands in for ``DeviceBindingRepository.get_by_id`` (retained-verify)."""

    def __init__(self, statuses: dict[int, str] | None = None) -> None:
        self._statuses = statuses or {}
        self.calls: list[int] = []

    def get_by_id(self, binding_id: int):
        self.calls.append(binding_id)
        status = self._statuses.get(binding_id)
        if status is None:
            return None
        return type("Rec", (), {"status": status})()


def _relay(
    bot_service=None,
    resolver=None,
    transport=None,
    publish_repo=None,
    collaborators=None,
    binding_repo=None,
) -> EngineRuntimeRelay:
    return EngineRuntimeRelay(
        bot_service or _BotService(),
        resolver or _Resolver(),
        transport or _Transport(),
        publish_repo or _PublishRepo(),
        collaborators or _Collaborators(),
        binding_repo or _BindingStatusRepo({1: "ACTIVE"}),
    )


def _service_bot_service(bot_pk: int = 100) -> _BotService:
    return _BotService(
        {(BOT, OWNER): {"bot_id": BOT, "bot_type": "service", "id": bot_pk}}
    )


# ── isolation: bot resolution precedes any device work ────────────────────────


@pytest.mark.asyncio
async def test_foreign_bot_raises_before_touching_the_device():
    """The transport must never be invoked for a bot the caller does not own.

    A 404 alone would not prove this: the Track A guard constrains SQL, not a
    device call, so a relay that forwarded first and filtered after would still
    have reached someone else's device.
    """
    resolver, transport = _Resolver(), _Transport()
    # The default store holds BOT owned by OWNER; we ask as someone else, so this
    # exercises "exists but not yours" rather than the weaker "nothing exists".
    relay = _relay(_BotService(), resolver, transport)

    with pytest.raises(BotNotFoundError):
        await relay.call(bot_id=BOT, owner_id="someone-else", stage="draft", method="GET", path="/api/sessions")

    assert transport.calls == []
    assert resolver.calls == []


@pytest.mark.asyncio
async def test_bot_is_resolved_with_the_callers_owner_id():
    bot_service = _BotService()
    await _relay(bot_service).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET", path="/api/sessions"
    )
    assert bot_service.calls == [(BOT, OWNER)]


# ── device readiness ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc", [DeviceNotBoundError("no binding"), ConnInfoBuildError("build failed")]
)
async def test_unreachable_device_is_one_retryable_error(exc):
    relay = _relay(resolver=_Resolver(raises=exc))
    with pytest.raises(EngineDeviceNotReadyError):
        await relay.call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions")


@pytest.mark.asyncio
async def test_unknown_provider_is_not_reported_as_not_ready():
    """Bad binding data is ours to fix; retrying will never help the caller."""
    relay = _relay(resolver=_Resolver(raises=UnknownProviderError("bogus")))
    with pytest.raises(UnknownProviderError):
        await relay.call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions")


# ── binding-status gate: only an ACTIVE binding may be dialed ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        "PENDING",
        "STOPPED",
        "OFFLINE",
        "RELEASING",
        "RELEASED",
        "FAILED",
        "WEIRD_FUTURE_STATUS",
    ],
)
async def test_non_active_binding_is_never_dialed(status):
    """A binding whose stored status is not ACTIVE must not be forwarded to.

    Production shape this pins: a freshly bound device is ``PENDING`` until it
    reports itself alive, and the engine backend on it is not listening yet —
    forwarding anyway surfaced an ordinary, self-healing boot window as an
    ERROR-level ``[Public 502]`` upstream alert. The retryable classification
    is the answer the contract already carries, and the transport is never
    touched, so no 502 is ever produced for such a state.
    """
    resolver, transport = _Resolver(), _Transport()
    relay = _relay(
        bot_service=_BotService(), resolver=resolver, transport=transport,
        binding_repo=_BindingStatusRepo({1: status}),
    )

    with pytest.raises(EngineDeviceNotReadyError):
        await relay.call(
            bot_id=BOT, owner_id=OWNER, stage="draft",
            method="GET", path="/api/sessions",
        )

    assert transport.calls == []


@pytest.mark.asyncio
async def test_a_missing_binding_row_fails_closed_to_not_ready():
    """The row vanishing between resolution and the gate is a refusal, not a dial."""
    resolver, transport = _Resolver(), _Transport()
    relay = _relay(
        bot_service=_BotService(), resolver=resolver, transport=transport,
        binding_repo=_BindingStatusRepo(),
    )

    with pytest.raises(EngineDeviceNotReadyError):
        await relay.call(
            bot_id=BOT, owner_id=OWNER, stage="draft",
            method="GET", path="/api/sessions",
        )

    assert transport.calls == []


class _ExplodingBindingRepo:
    """Models ``get_by_id`` itself raising (infrastructure failure)."""

    def get_by_id(self, binding_id):
        raise RuntimeError("binding table unreadable")


@pytest.mark.asyncio
async def test_an_unreadable_binding_status_fails_closed_to_not_ready():
    """Same whitelist as ``stage._binding_is_active``: unreadable → not ready."""
    resolver, transport = _Resolver(), _Transport()
    relay = _relay(
        bot_service=_BotService(), resolver=resolver, transport=transport,
        binding_repo=_ExplodingBindingRepo(),
    )

    with pytest.raises(EngineDeviceNotReadyError):
        await relay.call(
            bot_id=BOT, owner_id=OWNER, stage="draft",
            method="GET", path="/api/sessions",
        )

    assert transport.calls == []


@pytest.mark.asyncio
async def test_an_active_binding_still_dials():
    """The gate must not refuse a live device: one forward, exactly as before."""
    resolver, transport = _Resolver(), _Transport()
    relay = _relay(
        bot_service=_BotService(), resolver=resolver, transport=transport,
        binding_repo=_BindingStatusRepo({1: "ACTIVE"}),
    )

    await relay.call(
        bot_id=BOT, owner_id=OWNER, stage="draft",
        method="GET", path="/api/sessions",
    )

    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_a_published_pending_binding_is_never_dialed():
    """The published/invoke leg gets the same gate as the draft leg.

    A service bot's published stage runtime can be in its own boot window;
    selecting the binding from the publish record does not prove it is alive.
    """
    resolver, transport = _Resolver(), _Transport()
    repo = _PublishRepo({100: [_PublishRecord({"binding": {"online": 42}})]})
    relay = _relay(
        bot_service=_service_bot_service(100), resolver=resolver,
        transport=transport, publish_repo=repo,
        binding_repo=_BindingStatusRepo({42: "PENDING"}),
    )

    with pytest.raises(EngineDeviceNotReadyError):
        await relay.call(
            bot_id=BOT, owner_id=OWNER, stage="online",
            method="GET", path="/api/sessions",
        )

    assert transport.calls == []
    # The binding *was* selected from the publish record — the refusal came
    # after resolution, from the status gate, not from stage-not-live.
    assert resolver.binding_calls == [(42, OWNER, BOT)]


# ── envelope normalisation ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_success_envelope_is_normalised():
    transport = _Transport(
        {"success": True, "data": [{"id": "s1"}], "total": 7, "warning": "partial"}
    )
    result = await _relay(transport=transport).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET", path="/api/sessions"
    )
    assert result.data == [{"id": "s1"}]
    assert result.total == 7


@pytest.mark.asyncio
async def test_absent_total_is_none_not_zero():
    """Most engine list routes omit total; unknown is not empty."""
    result = await _relay(transport=_Transport({"success": True, "data": []})).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET", path="/api/sessions"
    )
    assert result.total is None


@pytest.mark.asyncio
async def test_engine_warning_text_never_escapes_the_relay():
    """The engine's caveat strings are internal prose, and some are not English.

    claude_code declares SESSION_CREATE limited with "teamclaw-aicoding-relay
    has no explicit sessions.create; OCB pre-allocates the sessionKey…";
    openclaw uses "通过 mcporter 命令启动". None of it may reach an external
    caller, so the relay logs it and carries nothing forward.
    """
    leak = "teamclaw-aicoding-relay has no explicit sessions.create"
    result = await _relay(
        transport=_Transport({"success": True, "data": {}, "warning": leak})
    ).call(bot_id=BOT, owner_id=OWNER, stage="draft", method="POST", path="/api/sessions")
    assert result.data == {}
    assert leak not in repr(result)


@pytest.mark.asyncio
async def test_success_false_inside_http_200_raises():
    """The engine reports business failure inside a 200; it must not pass."""
    transport = _Transport({"success": False, "message": "internal detail"})
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_missing_success_key_is_a_failure_on_enveloped_routes():
    """Only for routes that *do* use the envelope — see the raw-payload tests."""
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=_Transport({"data": {}})).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


# ── raw-payload routes (enveloped=False) ─────────────────────────────────────


@pytest.mark.asyncio
async def test_raw_payload_route_returns_the_whole_body_as_data():
    """``GET /api/engine/status`` answers with no envelope at all.

    It returns ``EngineManager.status()`` directly — ``{engine,
    active_connections, process, transition}``, no ``success`` and no ``data``
    wrapper. Treating it as enveloped would fail every call against a perfectly
    healthy device.
    """
    status = {
        "engine": "openclaw",
        "active_connections": 2,
        "process": {"running": True},
        "transition": {},
    }
    result = await _relay(transport=_Transport(status)).call(
        bot_id=BOT, stage="draft",
        owner_id=OWNER,
        method="GET",
        path="/api/engine/status",
        enveloped=False,
    )
    assert result.data == status
    assert result.total is None


@pytest.mark.asyncio
async def test_raw_payload_mode_still_rejects_a_non_dict_body():
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=_Transport(result="nope")).call(
            bot_id=BOT,
            owner_id=OWNER,
            stage="draft",
            method="GET",
            path="/api/engine/status",
            enveloped=False,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [None, [], "text", 42])
async def test_non_envelope_body_raises(body):
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=_Transport(result=body)).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_non_integer_total_is_dropped_rather_than_coerced():
    result = await _relay(
        transport=_Transport({"success": True, "data": [], "total": "many"})
    ).call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions")
    assert result.total is None


# ── transport failure translation ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_501_becomes_capability_unsupported():
    transport = _Transport(raises=DeviceAdapterHTTPStatusError(501, "no such capability"))
    with pytest.raises(EngineCapabilityUnsupportedError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/nodes"
        )


@pytest.mark.asyncio
async def test_engine_404_is_not_found_not_capability_unsupported():
    """The transport raises its not-found error for ANY adapter 404.

    The engine returns 404 for an unknown session id, an unknown model id, an
    unknown engine name — ordinary missing resources. Reporting those as
    "capability unsupported" would tell a caller polling a deleted session that
    its bot's engine lost the sessions capability. A capability the engine does
    not declare arrives as HTTP 501 instead, covered separately above.
    """
    transport = _Transport(raises=DeviceAdapterEndpointNotFoundError("no route"))
    with pytest.raises(EngineResourceNotFoundError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions/gone"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 403, 500, 502, 503])
async def test_other_statuses_become_upstream_errors(status):
    transport = _Transport(raises=DeviceAdapterHTTPStatusError(status, "boom"))
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_provider_not_ready_verdict_is_the_retryable_answer():
    """A trusted provider "no active devices" verdict is not an upstream fault.

    BaaS answers 404/503 NO_ACTIVE_DEVICES during a bot's boot/recycle
    window — a self-healing business state. The transport's
    ``DeviceAdapterNotReadyError`` must reach the not-ready answer (409,
    retryable), never the generic upstream-fault 502 an ERROR-level
    ``[Public 502]`` alarm fired on before (cf. ``_require_active_binding``,
    the same contract on our side of the boundary).
    """
    transport = _Transport(raises=DeviceAdapterNotReadyError("no active device"))
    with pytest.raises(EngineDeviceNotReadyError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_timeout_propagates_unwrapped():
    """504 is already the right public answer; wrapping would lose it."""
    transport = _Transport(raises=DeviceAdapterTimeoutError("too slow"))
    with pytest.raises(DeviceAdapterTimeoutError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_transport_not_ready_becomes_engine_device_not_ready():
    """DeviceAdapterNotReadyError must map to 409 EngineDeviceNotReadyError, not 502."""
    transport = _Transport(
        raises=DeviceAdapterNotReadyError("Adapter device is not ready")
    )
    with pytest.raises(EngineDeviceNotReadyError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
@pytest.mark.parametrize(
    ("transport_exc", "expected_exc"),
    [
        (
            DeviceAdapterNotReadyError("Adapter device is not ready"),
            EngineDeviceNotReadyError,
        ),
        (
            ValueError("Failed to resolve adapter connection (exc_type=BaasTransientServiceError)"),
            EngineUpstreamError,
        ),
        (
            DeviceAdapterTimeoutError("Adapter request timed out: GET /api/sessions"),
            DeviceAdapterTimeoutError,
        ),
    ],
)
async def test_transport_errors_map_consistently_across_stages(
    stage, transport_exc, expected_exc
):
    """After device resolution succeeds, transport errors map uniformly on draft, verify, and online."""
    resolver = _Resolver()
    transport = _Transport(raises=transport_exc)
    publish_repo = _PublishRepo(
        {100: [_PublishRecord({"binding": {"online": 42, "verify": 41}})]}
    )
    relay = _relay(
        bot_service=_service_bot_service(100),
        resolver=resolver,
        transport=transport,
        publish_repo=publish_repo,
        binding_repo=_BindingStatusRepo({1: "ACTIVE", 41: "ACTIVE", 42: "ACTIVE"}),
    )

    with pytest.raises(expected_exc):
        await relay.call(
            bot_id=BOT,
            owner_id=OWNER,
            stage=stage,
            method="GET",
            path="/api/sessions",
        )

    assert len(transport.calls) == 1


@pytest.mark.asyncio
async def test_every_argument_is_forwarded_verbatim():
    """Covers body/params/timeout too — dropping any of them must fail a test."""
    transport = _Transport()
    await _relay(transport=transport).call(
        bot_id=BOT, stage="draft",
        owner_id=OWNER,
        method="DELETE",
        path="/api/sessions/abc/messages",
        body={"b": 1},
        params={"p": 2},
        timeout=12.5,
    )
    assert transport.invocations[0] == {
        "conn_info": {"url": "http://device"},
        "method": "DELETE",
        "path": "/api/sessions/abc/messages",
        "body": {"b": 1},
        "params": {"p": 2},
        "timeout": 12.5,
    }


@pytest.mark.asyncio
async def test_the_forward_targets_the_device_resolved_for_that_bot():
    """The isolation invariant is "the right device or no device".

    Asserting only that *a* call happened would pass even if the relay reused a
    stale or wrong conn_info, so pin the dialled connection to what the resolver
    returned for this bot.
    """

    class _OtherResolver(_Resolver):
        def resolve_for_bot(self, bot_id, user_id, *, device_uuid=None):
            ctx = super().resolve_for_bot(bot_id, user_id, device_uuid=device_uuid)
            return DeviceContext(
                provider=ctx.provider,
                conn_info={"url": f"http://device-for-{bot_id}"},
                binding_id=ctx.binding_id,
                bot_id=ctx.bot_id,
                user_id=ctx.user_id,
                bot_type=ctx.bot_type,
            )

    transport = _Transport()
    await _relay(resolver=_OtherResolver(), transport=transport).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET", path="/api/sessions"
    )
    assert transport.invocations[0]["conn_info"] == {"url": f"http://device-for-{BOT}"}


# ── resolve_bot returns a narrow value object ────────────────────────────────


def test_resolve_bot_does_not_hand_back_device_internals():
    """``get_bot`` attaches device_binding (device_id / provider / props).

    Handlers on a public surface built to stop publishing device topology must
    not be one ``envelope(bot)`` away from shipping it.
    """
    bot_service = _BotService(
        {
            (BOT, OWNER): {
                "bot_id": BOT,
                "bot_type": "personal",
                "active_engine": "openclaw",
                "device_binding": {"device_id": "secret", "device_props": {"x": 1}},
            }
        }
    )
    facts = _relay(bot_service).resolve_bot(BOT, OWNER, OWNER)
    assert (facts.bot_id, facts.bot_type, facts.active_engine) == (
        BOT,
        "personal",
        "openclaw",
    )
    assert "secret" not in repr(facts)
    assert not hasattr(facts, "device_binding")


# ── transport failures outside the two named subclasses ──────────────────────


@pytest.mark.asyncio
async def test_bare_value_error_from_the_transport_is_an_upstream_error():
    """The transport contract documents a plain ValueError for HTTP failure.

    Letting it escape would answer 500 "Internal Server Error" for what is
    plainly an upstream problem.
    """
    transport = _Transport(raises=ValueError("connect failed"))
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_transport_device_offline_is_device_not_ready():
    """The transport boundary now translates a deterministic
    "runtime/sandbox no longer exists" adapter 500 into the provider-neutral
    ``DeviceOfflineError`` (a ``RuntimeError``, not a ``ValueError``).

    That must degrade the same way the resolver-stage offline state does
    (``ConnInfoBuildError`` -> ``EngineDeviceNotReadyError``): the runtime is
    gone and the caller should retry, not receive a raw 500 from the
    ``ValueError`` clause missing it.
    """
    transport = _Transport(raises=DeviceOfflineError("device no longer available"))
    with pytest.raises(EngineDeviceNotReadyError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_non_json_body_does_not_surface_as_a_config_error():
    """``httpx``'s ``.json()`` raises ``JSONDecodeError``, a ``ValueError``.

    That class is already mapped surface-wide to "Malformed engine
    configuration" — which would point a caller at their engine config when the
    real fault is a device returning a non-JSON body.
    """
    import json

    transport = _Transport(raises=json.JSONDecodeError("nope", "<<html>>", 0))
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/sessions"
        )


@pytest.mark.asyncio
async def test_a_failure_envelope_on_a_raw_route_still_fails():
    """A raw-payload route has no ``success`` key — but a transport can still
    answer one with a failure envelope.

    The community transport returns ``{"success": False, ...}`` for every call,
    so treating the raw branch as unconditionally successful made
    ``/api/engine/status`` answer 200 with empty defaults instead of surfacing
    the upstream failure.
    """
    transport = _Transport({"success": False, "message": "no device adapter"})
    with pytest.raises(EngineUpstreamError):
        await _relay(transport=transport).call(
            bot_id=BOT, owner_id=OWNER, stage="draft", method="GET",
            path="/api/engine/status", enveloped=False,
        )


@pytest.mark.asyncio
async def test_a_raw_payload_that_merely_lacks_success_is_still_accepted():
    """The genuine raw shape has no ``success`` key; only an explicit False fails."""
    status = {"engine": "openclaw", "active_connections": 1}
    result = await _relay(transport=_Transport(status)).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET",
        path="/api/engine/status", enveloped=False,
    )
    assert result.data == status


# ── service bots resolve through their published runtime binding ──────────────


@pytest.mark.asyncio
async def test_service_bot_resolves_through_its_published_binding():
    """A service bot's traffic must reach the *published* device.

    ``ac_bots.binding_id`` is the pre-publication draft — on the BaaS path the
    owner's own device, and the binding publishing produced is not on that
    column at all. Resolving by bot would send a caller's engine, model and
    approval calls to the wrong box while the bot they addressed runs elsewhere.
    """
    resolver = _Resolver()
    repo = _PublishRepo(
        {100: [_PublishRecord({"binding": {"online": 42, "verify": 41}})]}
    )
    relay = _relay(
        bot_service=_service_bot_service(100), resolver=resolver, publish_repo=repo,
        binding_repo=_BindingStatusRepo({42: "ACTIVE"}),
    )

    await relay.call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert resolver.binding_calls == [(42, OWNER, BOT)]
    # The by-bot entry point — the draft binding — must not be consulted at all.
    assert resolver.calls == []


@pytest.mark.asyncio
async def test_another_owners_publish_record_is_never_selected():
    """``bot_id`` is not unique across owners, so the lookup must not use it.

    The column carries no unique constraint and ``create_bot_for_others`` gives
    every user a bot called ``default``, so a lookup keyed on ``(bot_id, env)``
    returns whichever owner published most recently — which would forward this
    caller's request to *another owner's* running device. The owner-scoped bot
    resolution does not constrain a second query that never mentions the row it
    authorised; the ``ac_bots`` primary key does.

    Here the caller's bot is pk 100 and a different owner's same-named bot is
    pk 200, published later. Selecting by name would pick 999.
    """
    resolver = _Resolver()
    repo = _PublishRepo(
        {
            100: [_PublishRecord({"binding": {"online": 42}})],
            200: [_PublishRecord({"binding": {"online": 999}}, record_id=8)],
        }
    )

    await _relay(
        bot_service=_service_bot_service(100), resolver=resolver, publish_repo=repo,
        binding_repo=_BindingStatusRepo({42: "ACTIVE"}),
    ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert repo.calls and all(pk == 100 for pk, _ in repo.calls)
    assert resolver.binding_calls == [(42, OWNER, BOT)]


@pytest.mark.asyncio
async def test_only_a_successful_publish_record_is_used():
    """Newest-first, but the newest *successful* record is the running one."""
    resolver = _Resolver()
    repo = _PublishRepo(
        {
            100: [
                _PublishRecord({"binding": {"online": 77}}, status="building"),
                _PublishRecord({"binding": {"online": 42}}, status="success"),
            ]
        }
    )

    await _relay(
        bot_service=_service_bot_service(100), resolver=resolver, publish_repo=repo,
        binding_repo=_BindingStatusRepo({42: "ACTIVE"}),
    ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert resolver.binding_calls == [(42, OWNER, BOT)]


@pytest.mark.asyncio
async def test_personal_bot_still_resolves_by_bot():
    """The published-binding lookup is service-only; personal bots are unchanged."""
    resolver = _Resolver()
    repo = _PublishRepo()
    await _relay(resolver=resolver, publish_repo=repo).call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET", path="/api/models"
    )

    assert resolver.calls == [(BOT, OWNER)]
    assert resolver.binding_calls == []
    # No publish lookup for a personal bot — it has no publish record to find.
    assert repo.calls == []


@pytest.mark.asyncio
async def test_service_bot_without_a_published_runtime_is_stage_not_live():
    """No live online record is a dead stage, never a fall back to the draft.

    Falling back would resolve the owner's own device — the defect the
    published lookup replaced — and "not ready" would promise a retry that
    never helps. The typed refusal tells the operator the stage itself is not
    live, and the device is never touched.
    """
    transport = _Transport()
    with pytest.raises(EngineStageNotLiveError):
        await _relay(
            bot_service=_service_bot_service(100),
            transport=transport,
            publish_repo=_PublishRepo({}),
        ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert transport.calls == []


@pytest.mark.asyncio
async def test_service_bot_with_no_stage_binding_is_stage_not_live():
    """A publish record whose ``ext.binding`` names no usable stage."""
    resolver = _Resolver()
    with pytest.raises(EngineStageNotLiveError):
        await _relay(
            bot_service=_service_bot_service(100),
            resolver=resolver,
            publish_repo=_PublishRepo({100: [_PublishRecord({"binding": {}})]}),
        ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert resolver.binding_calls == []


@pytest.mark.asyncio
async def test_service_bot_without_a_primary_key_is_not_ready():
    """Without the pk there is no safe key, so refuse rather than guess.

    Falling back to a ``bot_id`` lookup here would reopen the cross-owner hole
    on exactly the path that cannot prove which row it is reading.
    """
    repo = _PublishRepo({100: [_PublishRecord({"binding": {"online": 42}})]})
    with pytest.raises(EngineDeviceNotReadyError):
        await _relay(
            bot_service=_BotService(
                {(BOT, OWNER): {"bot_id": BOT, "bot_type": "service"}}
            ),
            publish_repo=repo,
        ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert repo.calls == []


@pytest.mark.asyncio
async def test_published_stage_rereads_the_primary_key_once():
    """The key is re-read here, not carried on the facts.

    ``BotFacts`` is the caller-facing projection and deliberately does not
    carry ``ac_bots.id``; the published-stage path is the one consumer that no
    longer holds the row, so it pays a single narrow read. ``get_bot_pk`` and
    not ``get_bot``: the latter also fetches the device binding and template.
    """
    bot_service = _service_bot_service(100)
    repo = _PublishRepo({100: [_PublishRecord({"binding": {"online": 42}})]})
    resolver = _Resolver()

    await _relay(
        bot_service=bot_service, resolver=resolver, publish_repo=repo,
        binding_repo=_BindingStatusRepo({42: "ACTIVE"}),
    ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert bot_service.pk_calls == [(BOT, OWNER)]
    # Keyed on the re-read pk, so the record scan still lands on this bot's row.
    assert resolver.binding_calls == [(42, OWNER, BOT)]


@pytest.mark.asyncio
async def test_bot_deleted_between_adjudication_and_key_reread_is_not_found():
    """The one failure the re-read adds, and it must not read as "retry later".

    A bot that disappears after the operator adjudication is gone, not a device
    that is warming up. Folding it into ``EngineDeviceNotReadyError`` would
    invite a caller to retry a bot that no longer exists.
    """

    class _VanishingBotService(_BotService):
        def get_bot_pk(self, bot_id, user_id):
            raise BotNotFoundError(f"Bot not found: {bot_id}")

    repo = _PublishRepo({100: [_PublishRecord({"binding": {"online": 42}})]})
    with pytest.raises(BotNotFoundError):
        await _relay(
            bot_service=_VanishingBotService(
                {(BOT, OWNER): {"bot_id": BOT, "bot_type": "service", "id": 100}}
            ),
            publish_repo=repo,
        ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    # Refused before the publish scan, like every other "no safe key" answer.
    assert repo.calls == []


@pytest.mark.asyncio
async def test_publish_ext_is_read_when_it_arrives_as_json_text():
    """``ext`` is normally a parsed dict; the str form is handled the same."""
    resolver = _Resolver()
    repo = _PublishRepo({100: [_PublishRecord(json.dumps({"binding": {"online": 9}}))]})
    await _relay(
        bot_service=_service_bot_service(100), resolver=resolver, publish_repo=repo,
        binding_repo=_BindingStatusRepo({9: "ACTIVE"}),
    ).call(bot_id=BOT, owner_id=OWNER, stage="online", method="GET", path="/api/models")

    assert resolver.binding_calls == [(9, OWNER, BOT)]


@pytest.mark.asyncio
async def test_stage_draft_addresses_a_service_bots_draft_binding():
    """``stage="draft"`` resolves the bot's own pre-publication binding.

    The gated groups default to the draft workspace, so their forwards must
    reach the draft binding even though the bot is published. The draft
    lookup is the same owner-scoped ``resolve_for_bot`` a personal bot uses,
    and the publish records are not consulted at all.
    """
    resolver = _Resolver()
    repo = _PublishRepo(
        {100: [_PublishRecord({"binding": {"online": 42, "verify": 41}})]}
    )
    relay = _relay(
        bot_service=_service_bot_service(100), resolver=resolver, publish_repo=repo
    )

    await relay.call(
        bot_id=BOT, owner_id=OWNER, stage="draft",
        method="GET", path="/api/sessions",
    )

    assert resolver.calls == [(BOT, OWNER)]
    assert resolver.binding_calls == []
    assert repo.calls == []


@pytest.mark.asyncio
async def test_the_draft_stage_is_a_personal_bots_own_binding():
    """A personal bot has only the one binding — the draft stage is it."""
    resolver = _Resolver()
    await _relay(resolver=resolver).call(
        bot_id=BOT, owner_id=OWNER, stage="draft",
        method="GET", path="/api/sessions",
    )

    assert resolver.calls == [(BOT, OWNER)]
    assert resolver.binding_calls == []


# ── device resolution stays off the event loop ────────────────────────────────


@pytest.mark.asyncio
async def test_device_resolution_does_not_block_the_event_loop():
    """Resolution is blocking network I/O and must run in a worker thread.

    A BaaS-backed bot resolves through ``BaasService.get_ws_info``, a sync
    ``httpx`` call with a 30-second timeout. Run inline, it parks the loop for
    that whole time and stalls every unrelated request on the worker.

    The assertion is that the loop keeps running *while* resolution is in
    flight: this coroutine is what releases the resolver, so if resolution held
    the loop, nothing could ever release it and the wait below would time out.
    """
    entered = threading.Event()
    release = threading.Event()

    class _BlockingResolver(_Resolver):
        def resolve_for_bot(self, bot_id, user_id, *, device_uuid=None):
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError("resolution was never released")
            return super().resolve_for_bot(bot_id, user_id, device_uuid=device_uuid)

    relay = _relay(resolver=_BlockingResolver())
    task = asyncio.create_task(
        relay.call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/models")
    )

    for _ in range(500):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set(), "resolution never started"

    release.set()
    result = await asyncio.wait_for(task, timeout=5)
    assert result.data == {}


@pytest.mark.asyncio
async def test_bot_resolution_does_not_block_the_event_loop_either():
    """``BotService.get_bot`` is synchronous database work, so it offloads too.

    It does an owner-scoped row read plus device-binding and template fetches,
    and the operator adjudication may add a collaborator query. Left on the loop it
    stalls every unrelated request for the length of one slow round trip.
    """
    entered = threading.Event()
    release = threading.Event()

    class _BlockingBotService(_BotService):
        def get_bot(self, bot_id, user_id):
            entered.set()
            if not release.wait(timeout=5):
                raise AssertionError("resolution was never released")
            return super().get_bot(bot_id, user_id)

    relay = _relay(bot_service=_BlockingBotService())
    task = asyncio.create_task(
        relay.call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/models")
    )

    for _ in range(500):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set(), "resolution never started"

    release.set()
    assert (await asyncio.wait_for(task, timeout=5)).data == {}


@pytest.mark.asyncio
async def test_resolve_bot_off_loop_returns_the_same_facts():
    relay = _relay()
    assert await relay.resolve_bot_off_loop(
        BOT, OWNER, OWNER
    ) == relay.resolve_bot(BOT, OWNER, OWNER)


@pytest.mark.asyncio
async def test_prepaid_facts_skip_the_second_resolution():
    """A gated route resolves once, not once per gate plus once per forward."""
    bot_service = _BotService()
    relay = _relay(bot_service=bot_service)

    facts = await relay.resolve_bot_off_loop(BOT, OWNER, OWNER)
    assert bot_service.calls == [(BOT, OWNER)]

    await relay.call(
        bot_id=BOT, stage="draft", owner_id=OWNER, method="GET",
        path="/api/models", facts=facts,
    )
    assert bot_service.calls == [(BOT, OWNER)], "the forward re-resolved the bot"


@pytest.mark.asyncio
async def test_an_ungated_route_still_resolves_its_own_bot():
    """``facts=None`` must not become a way to skip the ownership proof."""
    bot_service = _BotService()
    relay = _relay(bot_service=bot_service)

    await relay.call(bot_id=BOT, owner_id=OWNER, stage="draft", method="GET", path="/api/models")
    assert bot_service.calls == [(BOT, OWNER)]


# ── the operator adjudication ─────────────────────────────────────────────────


def test_the_owner_is_an_operator():
    """The owner resolves their own bot with no configured collaborator row —
    the level policy (including its DB-free owner short-circuit) is the real
    ``CollaboratorService``'s, delegated to, not re-implemented at the gate."""
    collaborators = _Collaborators()
    facts = _relay(collaborators=collaborators).resolve_bot(BOT, OWNER, OWNER)
    assert facts.owner_id == OWNER


@pytest.mark.parametrize(
    "level", [PermissionLevel.MEMBER, PermissionLevel.ADMIN]
)
def test_a_member_or_admin_collaborator_resolves_the_bot(level):
    """A coding app keeps ``bot_type='personal'`` while taking collaborators —
    its team operates the bot from their own accounts."""
    bots = {(BOT, OWNER): {"bot_id": BOT, "owner_id": OWNER, "id": 100}}
    collaborators = _Collaborators({(100, "u2"): level})
    relay = _relay(
        bot_service=_BotService(bots), collaborators=collaborators
    )
    assert relay.resolve_bot(BOT, OWNER, "u2").bot_id == BOT
    # Keyed on the primary key of the row ownership was proven against —
    # ``bot_id`` is not unique across owners.
    assert collaborators.calls == [(100, "u2", OWNER)]


def test_a_non_collaborator_is_the_masked_not_found():
    """A refused caller cannot tell a bot they may not operate from one that
    does not exist — same exception type, mapped to the same public body."""
    with pytest.raises(BotNotFoundError):
        _relay().resolve_bot(BOT, OWNER, "stranger")


def test_a_public_bot_grants_operation_to_no_one():
    """Visibility is not authorization: the audience talks to a public bot
    over the chat path; operating it stays with its owner and collaborators."""
    bots = {(BOT, OWNER): {"bot_id": BOT, "owner_id": OWNER, "public": "1"}}
    relay = _relay(bot_service=_BotService(bots))
    with pytest.raises(BotNotFoundError):
        relay.resolve_bot(BOT, OWNER, "stranger")


def test_the_refusal_logs_the_caller_and_the_owner(caplog):
    """The response cannot carry either id (it is a fixed masked 404), so the
    log line at the point of refusal is an operator's only record of who
    asked for whose bot."""
    import logging

    with caplog.at_level(logging.WARNING):
        with pytest.raises(BotNotFoundError):
            _relay().resolve_bot(BOT, OWNER, "stranger")
    line = next(r for r in caplog.records if "not an operator" in r.getMessage())
    assert "stranger" in line.getMessage() and OWNER in line.getMessage()


def test_a_collaborator_lookup_failure_refuses():
    """Fails closed: the direction of the guess decides what a database blip
    does, and it must not admit a stranger."""

    class _Broken:
        def get_explicit_permission_level(self, *, bot, user_id, env=None):
            raise RuntimeError("collaborator service unavailable")

    with pytest.raises(BotNotFoundError):
        _relay(collaborators=_Broken()).resolve_bot(BOT, OWNER, "u2")


@pytest.mark.parametrize(
    ("failure_mode", "expected_status", "expected_message"),
    [
        pytest.param("baas_no_active_devices", 409, "Bot device is not ready", id="no-active-devices"),
        pytest.param("baas_bot_not_found", 409, "Bot device is not ready", id="bot-not-found"),
        pytest.param("baas_unstructured_404", 502, "Engine service error", id="unstructured-404"),
        pytest.param("baas_502", 502, "Engine service error", id="baas-502"),
        pytest.param("baas_read_timeout", 502, "Engine service error", id="baas-read-timeout"),
        pytest.param("adapter_connect_error", 502, "Engine service error", id="adapter-connect-error"),
        pytest.param("adapter_read_timeout", 504, "Engine request timed out", id="adapter-read-timeout"),
    ],
)
def test_relay_public_error_logging_does_not_leak_upstream_sentinels(
    caplog, failure_mode, expected_status, expected_message
):
    """Real OpenAPI @envelope_errors + error_logging must never log or return upstream sentinels."""
    import logging
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    import httpx

    from agentclaw.community.adapters.http.openapi_v1.responses import envelope_errors
    from agentclaw.community.core.service_bot.services.baas_service import BaasService
    from agentclaw.community.core.service_bot.services.deploy.managed_composer import (
        ManagedDeployConfigComposer,
    )
    from agentclaw.community.plugins.community.device_adapter_transport import (
        CommunityDeviceAdapterTransport,
    )
    from agentclaw.community.plugins.local.http_client import LocalHttpClient
    from tests.community.adapters.http.openapi_v1.conftest import (
        mount_public_error_handlers,
    )
    from tests.community.core.service_bot.services.deploy._noop_storage_policy import (
        NoopStoragePolicy,
    )

    sentinel = "dummy-upstream-traceback-sentinel"
    baas_http = LocalHttpClient(base_url="http://baas.fake")
    general_http = LocalHttpClient(base_url="")

    def _baas_err(status_code: int, payload: dict) -> MagicMock:
        resp = MagicMock()
        resp.status_code = status_code
        resp.text = json.dumps(payload)
        req = httpx.Request("GET", "http://baas.fake/api/v1/bots/bot-uuid-relay/http-info")
        resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            message=f"HTTP {status_code}: {sentinel}",
            request=req,
            response=httpx.Response(status_code=status_code, json=payload, request=req),
        )
        return resp

    if failure_mode == "baas_no_active_devices":
        baas_http.set_response(
            "get", _baas_err(404, {"detail": {"error": "NO_ACTIVE_DEVICES", "diagnostic": sentinel}})
        )
    elif failure_mode == "baas_bot_not_found":
        baas_http.set_response(
            "get", _baas_err(404, {"detail": {"error": "BOT_NOT_FOUND", "diagnostic": sentinel}})
        )
    elif failure_mode == "baas_unstructured_404":
        baas_http.set_response(
            "get", _baas_err(404, {"error": "unknown_not_found", "message": sentinel})
        )
    elif failure_mode == "baas_502":
        baas_http.set_response("get", _baas_err(502, {"detail": sentinel}))
    elif failure_mode == "baas_read_timeout":
        def _baas_timeout(*_args, **_kwargs):
            raise httpx.ReadTimeout(sentinel)

        baas_http.set_override("get", _baas_timeout)
    else:
        ok_resp = MagicMock()
        ok_resp.raise_for_status.return_value = None
        ok_resp.json.return_value = {
            "code": 0,
            "data": {
                "http_url": "https://adapter.internal/proxypass/target/api/sessions",
                "token": "dummy",
                "target": "TECLAW_bot@1:20003",
            },
        }
        baas_http.set_response("get", ok_resp)
        if failure_mode == "adapter_connect_error":
            def _adapter_connect(*_args, **_kwargs):
                raise httpx.ConnectError(sentinel)

            general_http.set_override("get", _adapter_connect)
        else:
            def _adapter_timeout(*_args, **_kwargs):
                raise httpx.ReadTimeout(sentinel)

            general_http.set_override("get", _adapter_timeout)

    binding_repo = MagicMock()
    binding_repo.get_by_id.return_value = SimpleNamespace(device_id="bot-uuid-relay")
    baas_service = BaasService(
        deploy_composer=ManagedDeployConfigComposer(
            storage_path=MagicMock(),
            sandbox_registry=MagicMock(),
            bot_repo=MagicMock(),
            storage_policy=NoopStoragePolicy(),
        ),
        startup_script_reader=MagicMock(**{"get_body.return_value": ""}),
        baas_api_base="http://baas.fake",
        tenant="team_claw",
        template_uuid="tpl",
        bot_repo=MagicMock(),
        bot_publish_repo=MagicMock(),
        system_config_service=MagicMock(),
        storage_path=MagicMock(),
        device_binding_repo=binding_repo,
        default_ttl_minutes=10080,
        sandbox_registry=MagicMock(),
        http_client=baas_http,
        general_http_client=general_http,
        secret_resolver=MagicMock(),
        common_whitelist_service=MagicMock(),
        outbound_rule_provider=MagicMock(),
    )

    class _BaasResolver(_Resolver):
        def resolve_for_bot(self, bot_id, user_id, *, device_uuid=None):
            return DeviceContext(
                provider="baas",
                conn_info={"binding_id": 1, "engine_port": 20003},
                binding_id=1,
                bot_id=bot_id,
                user_id=user_id,
                bot_type="personal",
            )

    relay = _relay(
        resolver=_BaasResolver(),
        transport=CommunityDeviceAdapterTransport(baas_service),
    )

    app = FastAPI()
    mount_public_error_handlers(app)

    @app.get("/openapi/v1/bots/{bot_id}/sessions")
    @envelope_errors
    async def list_sessions(bot_id: str, request: Request):
        await relay.call(
            bot_id=bot_id,
            owner_id=OWNER,
            stage="draft",
            method="GET",
            path="/api/sessions",
        )
        return {"ok": True}

    with caplog.at_level(logging.INFO):
        response = TestClient(app).get(f"/openapi/v1/bots/{BOT}/sessions")

    assert response.status_code == expected_status
    body = response.json()
    assert body["code"] == expected_status * 1000
    assert body["message"] == expected_message
    assert body["data"] is None
    assert "Traceback (most recent call last):" in caplog.text
    assert sentinel not in response.text
    assert sentinel not in caplog.text
