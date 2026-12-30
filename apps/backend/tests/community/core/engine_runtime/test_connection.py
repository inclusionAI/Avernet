"""Unit tests for EngineConnectionService (Track C, Task 10)."""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from agentclaw.community.core.bot_collaborator.models import PermissionLevel
from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
)
from agentclaw.community.core.engine_runtime.connection import (
    CONNECTION_TTL_SECONDS,
    EngineConnectionService,
)
from agentclaw.community.core.engine_runtime.errors import (
    EngineBotTypeNotSupportedError,
    EngineDeviceNotReadyError,
    EngineUpstreamError,
)
from agentclaw.community.di.config import GatewayEndpoint

OWNER = "owner-1"
BOT = "bot-1"


@pytest.fixture(autouse=True)
def _pinned_env(monkeypatch):
    """This service no longer reads the environment — the composition root hands
    it an already-resolved endpoint — but the device and bot stubs below reach
    code that still does. Pinned so a runner with ``SERVER_ENV`` set cannot make
    these outcomes depend on where they ran."""
    monkeypatch.delenv("SERVER_ENV", raising=False)
    monkeypatch.delenv("REAL_SERVER_ENV", raising=False)
    monkeypatch.delenv("ALIPAY_APP_ENV", raising=False)


class _Bots:
    def __init__(self, engine="openclaw", bot_type="personal", public="0"):
        self.engine = engine
        self.bot_type = bot_type
        self.public = public
        self.calls = []

    def get_bot_by_address(self, bot_id, user_id):
        return self.get_bot(bot_id, user_id)

    def get_bot(self, bot_id, user_id):
        self.calls.append((bot_id, user_id))
        if (bot_id, user_id) != (BOT, OWNER):
            raise BotNotFoundError(bot_id)
        return {
            "bot_id": bot_id,
            "owner_id": user_id,
            "bot_type": self.bot_type,
            "active_engine": self.engine,
            "public": self.public,
            "id": 100,
        }


class _Bindings:
    """Stands in for the binding repository's owner-scoped active lookup.

    Counts calls: this endpoint must reach the device provider exactly once,
    and the regression it guards is a second, redundant ``get_ws_info``.
    """

    def __init__(self, binding_id: int | None = 42, raises=None):
        self._binding_id = binding_id
        self.raises = raises
        self.calls: list[tuple[str, str]] = []

    def get_by_id(self, binding_id):
        return SimpleNamespace(id=binding_id, status="ACTIVE")

    def get_active_by_bot_and_owner(self, bot_id, owner_id):
        self.calls.append((bot_id, owner_id))
        if self.raises:
            raise self.raises
        if self._binding_id is None:
            return None
        return SimpleNamespace(id=self._binding_id)


class _Devices:
    """Stands in for the device provider.

    Models the BaaS relay contract: ``url`` is a finished WebSocket URL the
    provider builds *around the path it is asked for*, addressed to the hop
    behind the gateway. Tests that care about the URL override it; the rest get
    one built from the requested path, so the path this endpoint sends and the
    path a caller ends up connecting to stay tied together the way they are in
    production.
    """

    def __init__(self, **overrides):
        defaults = dict(type="remote", target="tgt", token="tok", available=True)
        self._url_override = overrides.pop("url", None)
        self.info = SimpleNamespace(url="", **{**defaults, **overrides})
        self.kwargs = None
        self.raises: Exception | None = None

    def get_device_connection(self, **kwargs):
        self.kwargs = kwargs
        if self.raises is not None:
            raise self.raises
        if self._url_override is None:
            target = self.info.target
            self.info.url = f"wss://proxy.example/proxypass/{target}{kwargs['path']}"
        else:
            self.info.url = self._url_override
        return self.info


#: A routing target as the ARCA provider spells one: ``ARCA_`` + the
#: ``@alt``-suffixed sandbox id + the engine adapter's port.
ARCA_TARGET = "ARCA_ARCA-SANDBOX-abc123@0:20003"
ARCA_TOKEN = "eyJhbGciOiJIUzI1NiIs"

#: What the endpoint must publish for :data:`ARCA_TARGET` on an openclaw bot.
#: Spelled out in full rather than assembled from parts, so a change to any of
#: the four pieces — gateway origin, published prefix, target, credential
#: parameter — has to be restated here deliberately.
ARCA_URL = (
    "wss://gw.example/openapi/v1/bots/messages/ws/"
    "ARCA_ARCA-SANDBOX-abc123@0:20003/api/openclaw/ws"
    f"?x-proxypass-token={ARCA_TOKEN}"
)


def _arca(**overrides):
    """The ARCA provider's shape: a bare routing target, a signed credential,
    and **no url** — it composes none in any mode and is never handed the
    in-device path that would have to go into one.

    ``url=""`` is the load-bearing part: ``_Devices`` otherwise synthesises a
    BaaS-style relay URL, which would send these cases down the re-addressing
    branch and quietly stop testing the composed one.
    """
    return _Devices(
        **{
            "type": "proxy",
            "target": ARCA_TARGET,
            "token": ARCA_TOKEN,
            "url": "",
            **overrides,
        }
    )


def _gateway(base="https://gw.example"):
    """The endpoint the composition root resolved for this environment.

    Which of the configured hosts that is, is decided in DI — see
    ``test_config_module`` for the pre/prod selection itself."""
    return GatewayEndpoint(base_url=base)


class _Collaborators:
    """Stands in for ``CollaboratorService.get_permission_level``."""

    def __init__(self, levels=None):
        self._levels = levels or {}
        self.calls = []

    def get_operable_permission_level(self, *, bot, user_id, env=None):
        # Recorded unconditionally — the owner short-circuit is the real
        # service's; skipping the record here made the owner assertions
        # tautological. Effective-ladder shape: the record drives the answer.
        bot_pk = int(bot.get("id") or 0)
        owner_id = str(bot.get("owner_id") or "")
        self.calls.append((bot_pk, user_id, owner_id))
        if user_id == owner_id:
            return PermissionLevel.OWNER
        return self._levels.get((bot_pk, user_id), PermissionLevel.NONE)

    def get_explicit_permission_level(self, *, bot, user_id, env=None):
        # The configured rows ARE explicit rows: the operator gate adjudicates
        # on the explicit ladder now, and both ladders read the same table.
        return self.get_operable_permission_level(bot=bot, user_id=user_id, env=env)


class _PublishRepo:
    """Stands in for the publish repository (published-stage sockets)."""

    def __init__(self, by_pk=None):
        self._by_pk = by_pk or {}
        self.calls = []

    def list_by_source_bot(self, source_bot_pk, env):
        self.calls.append((source_bot_pk, env))
        return list(self._by_pk.get(source_bot_pk, []))


def _svc(
    bots=None,
    bindings=None,
    devices=None,
    gateway=None,
    collaborators=None,
    publish_repo=None,
    desktop=None,
    a2a_issuance_gate=None,
):
    return EngineConnectionService(
        bots or _Bots(),
        bindings or _Bindings(),
        devices or _Devices(),
        gateway if gateway is not None else _gateway(),
        collaborators or _Collaborators(),
        publish_repo or _PublishRepo(),
        desktop_connections=desktop or Mock(),
        a2a_issuance_gate=a2a_issuance_gate,
    )


def _build(svc, caller_id=OWNER, stage="draft"):
    return svc.build(bot_id=BOT, owner_id=OWNER, caller_id=caller_id, stage=stage)


def test_foreign_bot_raises_before_resolving_a_device():
    bindings = _Bindings(raises=AssertionError("must not be reached"))
    with pytest.raises(BotNotFoundError):
        _svc(bindings=bindings).build(
            bot_id=BOT, owner_id="someone-else", caller_id=OWNER, stage="draft"
        )


def test_the_resolved_owner_is_passed_as_the_operator():
    """The operator id is routing and bookkeeping downstream, and it must be
    the resolved owner even when a collaborator holds the channel: some
    device-service implementations apply collaborator-blind permission models
    to it, and the BaaS path keys instance affinity on it — per-caller values
    would pin two operators of one (bot, stage) to different instances."""
    devices = _Devices()
    _build(_svc(devices=devices))
    assert devices.kwargs["operator"].staff_id == OWNER
    assert devices.kwargs["binding_id"] == 42
    assert devices.kwargs["ttl"] == CONNECTION_TTL_SECONDS


def test_relay_mode_is_requested_so_the_provider_returns_a_finished_url():
    """The BaaS provider fills ``url`` only for relay mode. Leaving the mode
    unset gets a bare routing target back, which a deployment without a proxy
    gateway cannot turn into a URL at all."""
    devices = _Devices()
    _build(_svc(devices=devices))
    assert devices.kwargs["ws_conn_mode"] == "relay"


def test_the_authenticated_caller_travels_alongside_the_owner_operator():
    """The operator stays the resolved owner (the rule pinned above); the
    user-level gray gate must not inherit that bucket. Collaborator sessions
    key on the authenticated caller, or "owner in whitelist, collaborator
    out" would leak the face and the reverse would deny legit members."""
    devices = _Devices()
    collaborators = _Collaborators({(100, "collab-1"): PermissionLevel.ADMIN})
    _build(
        _svc(devices=devices, collaborators=collaborators), caller_id="collab-1"
    )
    assert devices.kwargs["operator"].staff_id == OWNER
    assert devices.kwargs["caller_id"] == "collab-1"


def test_withheld_a2a_reaches_the_result_as_an_explicit_refusal():
    """A face withheld by the gray gate must surface as ``a2a_withheld`` —
    the client distinguishes it from "no address available" and disables
    ws-derivation/probing so out-of-list users stay on v3 even in direct
    topologies where a derived address would answer."""
    devices = _Devices(a2a_base_url="", a2a_withheld=True)
    result = _build(_svc(devices=devices))
    assert result.a2a_withheld is True
    assert {s.kind for s in result.sockets} == {"chat"}


# ── desktop 分支的灰度门（review R5-F1：不绕行） ─────────────────────────────

def _desktop_connections(mode="direct"):
    connections = Mock()
    connections.config.mode = mode
    # relay 形态的 ws_url 必须是网关可 re-address 的完整 URL（与 desktop
    # relay 生产契约一致）；direct 只需本机可达地址。
    ws_url = (
        "wss://hop.example/proxypass/127.0.0.1:20003"
        "/api/openclaw/ws?x-proxypass-token=tok"
        if mode != "direct"
        else "ws://127.0.0.1:20003/api/openclaw/ws"
    )
    connections.resolve.return_value = SimpleNamespace(
        target="127.0.0.1:20003",
        token="tok",
        ws_url=ws_url,
        expires_at="2099-01-01T00:00:00Z",
    )
    return connections


class _StaticGate:
    def __init__(self, allowed: bool):
        self._allowed = allowed
        self.calls: list[str] = []

    def allows_face(self, staff_id):
        self.calls.append(staff_id)
        return self._allowed


def test_desktop_direct_passes_the_gray_gate_before_its_early_return():
    """Desktop direct returns before the shared assembly runs — the gate must
    judge on that path too (a denial signs ``a2a_withheld`` so clients refuse
    ws-derivation), or an empty gray list leaves desktop users on A2A."""
    gate = _StaticGate(False)
    result = _build(
        _svc(
            bots=_Bots(bot_type="desktop"),
            desktop=_desktop_connections("direct"),
            a2a_issuance_gate=gate,
        )
    )
    assert result.a2a_withheld is True
    assert result.transport_mode == "direct"
    assert {s.kind for s in result.sockets} == {"chat"}
    assert gate.calls, "desktop path must actually consult the gate"


def test_desktop_direct_allows_a_whitelisted_user_through():
    gate = _StaticGate(True)
    result = _build(
        _svc(
            bots=_Bots(bot_type="desktop"),
            desktop=_desktop_connections("direct"),
            a2a_issuance_gate=gate,
        )
    )
    assert result.a2a_withheld is False


def test_desktop_relay_path_is_gated_as_well():
    """Relay keeps the SimpleNamespace assembly run; the withheld flag must
    travel from the desktop decision through that namespace to the result."""
    gate = _StaticGate(False)
    result = _build(
        _svc(
            bots=_Bots(bot_type="desktop"),
            desktop=_desktop_connections("relay"),
            a2a_issuance_gate=gate,
        )
    )
    assert result.a2a_withheld is True
    assert result.transport_mode == "relay"


def test_desktop_judges_the_authenticated_caller_not_the_owner():
    collaborators = _Collaborators({(100, "collab-1"): PermissionLevel.ADMIN})
    gate = _StaticGate(False)
    _build(
        _svc(
            bots=_Bots(bot_type="desktop"),
            desktop=_desktop_connections("direct"),
            collaborators=collaborators,
            a2a_issuance_gate=gate,
        ),
        caller_id="collab-1",
    )
    assert gate.calls == ["collab-1"]


def test_desktop_gate_failure_withholds_only_the_face():
    """Same isolation contract as the BaaS path: a gate that raises may not
    break desktop connection issuance — it withholds the a2a face only."""
    gate = Mock()
    gate.allows_face.side_effect = RuntimeError("config store down")
    result = _build(
        _svc(
            bots=_Bots(bot_type="desktop"),
            desktop=_desktop_connections("direct"),
            a2a_issuance_gate=gate,
        )
    )
    assert result.a2a_withheld is True
    assert result.sockets[0].url == "ws://127.0.0.1:20003/api/openclaw/ws"


def test_desktop_without_a_gate_keeps_the_additive_default():
    """Unwired wiring (legacy/test assembly) passes through — withheld=False,
    zero behavior change, mirroring the BaaS-service idiom."""
    result = _build(
        _svc(bots=_Bots(bot_type="desktop"), desktop=_desktop_connections("direct"))
    )
    assert result.a2a_withheld is False


def test_the_engines_socket_path_is_requested_from_the_provider():
    """The relay URL is built server-side *around* this path, so it has to be
    the bot's own engine. The provider default is openclaw's, and the engine
    closes a socket whose pinned engine is not the active one."""
    devices = _Devices()
    _build(_svc(bots=_Bots(engine="claude_code"), devices=devices))
    assert devices.kwargs["path"] == "/api/claude_code/ws"


def test_a_relay_url_the_gateway_prefix_cannot_express_is_refused():
    """``/wsrelay/{session_id}`` cannot be rebuilt from a target and a path, and
    the gateway only rewrites ``/openapi/v1/bots/messages/ws/`` onto ``/proxypass/``. Publishing the
    provider's own URL instead would name the hop behind the gateway."""
    devices = _Devices(url="wss://relay.example/wsrelay/s1/api/openclaw/ws")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_the_socket_carries_the_ws_credential_not_the_http_one():
    """The local provider's healthy path returns http-info's token while the
    address comes from ws-info's target — publishing `token` there would pair a
    ws URL with the wrong credential."""
    devices = _Devices(token="http-tok", ws_token="ws-tok")
    result = _build(_svc(devices=devices))
    assert result.sockets[0].url.endswith("?x-proxypass-token=ws-tok")


def test_a_local_socket_uses_the_ws_target_not_the_http_target():
    """Local HTTP and WebSocket credentials are issued for different targets."""
    devices = _Devices(
        type="local",
        target="LOCAL_bot@template:20010",
        token="http-tok",
        ws_target="127.0.0.1:18789",
        ws_token="ws-tok",
    )
    result = _build(_svc(devices=devices))
    assert result.sockets[0].url == "ws://127.0.0.1:18789/api/openclaw/ws"


def test_the_socket_expiry_describes_the_ws_credential():
    """Same pairing for the expiry: `expires_at` describes the http token, which
    is not what was published."""
    devices = _Devices(
        token="http-tok",
        ws_token="ws-tok",
        expires_at="",
        ws_expires_at="2026-07-30T20:00:00Z",
    )
    result = _build(_svc(devices=devices))
    assert result.expires_at == "2026-07-30T20:00:00+00:00"


def test_a_provider_issuing_no_ws_credential_still_uses_its_token():
    """Providers that do not distinguish the two leave `ws_token` empty."""
    devices = _Devices(token="only-tok", ws_token="")
    result = _build(_svc(devices=devices))
    assert result.sockets[0].url.endswith("?x-proxypass-token=only-tok")


def test_a_failing_provider_is_an_upstream_error_not_a_500():
    """A ws-info call that times out reaches here as ``BaasDeviceServiceError``.
    The bot's device may be healthy, so this is an upstream fault — and
    uncaught it would be a 500 on a condition that has a name."""
    from agentclaw.community.core.devices.services.baas_device_service import (
        BaasDeviceServiceError,
    )

    devices = _Devices()
    devices.raises = BaasDeviceServiceError("ws-info timed out")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


@pytest.mark.parametrize(
    "error_name", ["DeviceNotFoundError", "InvalidDeviceStatusError"]
)
def test_an_unusable_device_is_not_ready_rather_than_a_500(error_name):
    """No binding, a failed one, or one the operator cannot reach — the same
    class of answer as a device that will not resolve."""
    import agentclaw.community.core.devices.errors as device_errors

    devices = _Devices()
    devices.raises = getattr(device_errors, error_name)("nope")
    with pytest.raises(EngineDeviceNotReadyError):
        _build(_svc(devices=devices))


def test_a_deployment_fronting_no_gateway_is_an_upstream_error():
    """The community build's normal state. Letting an empty host through would
    publish an address nothing serves, on a condition that has a name."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(gateway=_gateway(base="")))


def test_a_gateway_base_without_a_scheme_is_an_upstream_error():
    """``gw.example/openapi/v1/bots/messages/ws/…`` is not openable. Refused rather than published,
    since the value comes from a deployment overlay this build does not own."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(gateway=_gateway(base="gw.example")))


def test_the_relay_url_is_readdressed_onto_the_gateway():
    result = _build(_svc())
    assert result.sockets[0].url == (
        "wss://gw.example/openapi/v1/bots/messages/ws/tgt/api/openclaw/ws?x-proxypass-token=tok"
    )


def test_the_published_url_never_names_the_hop_behind_the_gateway():
    assert "proxypass/" not in _build(_svc()).sockets[0].url


def test_an_http_gateway_base_becomes_ws():
    """The branch singlebox actually runs — its overlay ships an http base."""
    result = _build(_svc(gateway=_gateway(base="http://127.0.0.1:9999")))
    assert result.sockets[0].url.startswith(
        "ws://127.0.0.1:9999/openapi/v1/bots/messages/ws/"
    )


def test_a_gateway_base_already_spelled_as_a_socket_origin_is_kept():
    result = _build(_svc(gateway=_gateway(base="wss://gw.example")))
    assert result.sockets[0].url.startswith(
        "wss://gw.example/openapi/v1/bots/messages/ws/"
    )


@pytest.mark.parametrize(
    "base", ["https://gw.example/api", "https://gw.example/http://x"]
)
def test_a_gateway_base_carrying_a_path_is_refused(base):
    """``/engine`` has to sit at the root — that is where the gateway's rewrite
    is anchored. A base with a path would double the namespace (``/api/openapi/v1/bots/messages/ws/…``), which the
    gateway does not route, so the socket would be unopenable rather than
    named."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(gateway=_gateway(base=base)))


def test_a_trailing_slash_and_stray_whitespace_are_normalised():
    result = _build(_svc(gateway=_gateway(base="  https://gw.example//  ")))
    assert result.sockets[0].url.startswith(
        "wss://gw.example/openapi/v1/bots/messages/ws/"
    )


def test_a_relay_url_carrying_a_fragment_is_refused():
    """Everything after a ``#`` is a path we would silently drop, and a browser
    never sends a fragment — so the URL is already broken upstream. Named rather
    than re-addressed into something shorter that merely looks valid."""
    devices = _Devices(url="wss://proxy.example/proxypass/tgt#/api/openclaw/ws")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_a_provider_query_is_preserved_and_the_credential_appended():
    """The provider owns this URL. Assigning our own query would drop whatever
    it set and fail the socket with nothing pointing at why."""
    devices = _Devices(
        url="wss://proxy.example/proxypass/tgt/api/openclaw/ws?session=s1"
    )
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == (
        "wss://gw.example/openapi/v1/bots/messages/ws/tgt/api/openclaw/ws"
        "?session=s1&x-proxypass-token=tok"
    )


def test_the_provider_path_is_carried_through_verbatim():
    """Whatever the provider put after its routing prefix is what a caller
    connects to — this endpoint holds no opinion about that grammar."""
    devices = _Devices(url="wss://proxy.example/proxypass/tgt/v2/api/openclaw/ws")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url.startswith(
        "wss://gw.example/openapi/v1/bots/messages/ws/tgt/v2/api/openclaw/ws?"
    )


@pytest.mark.parametrize("base", ["https://gw.example/#", "https://gw.example/?x=1"])
def test_a_gateway_base_carrying_url_delimiters_is_refused(base):
    """A ``#`` here ends the path before the engine prefix is appended, putting
    the credential in a fragment a browser never sends — the same silent harm
    escaping the target closes, reached through the other half of the URL."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(gateway=_gateway(base=base)))


@pytest.mark.parametrize(
    "devices",
    [
        pytest.param(_Devices(ws_token="tok\ud800"), id="credential"),
        pytest.param(
            _Devices(url="wss://p.example/proxypass/t\ud800/ws"), id="relay-url"
        ),
        pytest.param(
            _Devices(type="local", target="127.0.0.1\ud800:20003"), id="local-target"
        ),
    ],
)
def test_an_unencodable_value_is_named_rather_than_a_500(devices):
    """A lone surrogate survives ``json.loads``, so a provider's response can
    carry one. It would then fail either ``quote`` or the response serialiser —
    a 500 on a value we can describe."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_no_upstream_error_message_ever_carries_the_credential():
    """One of these messages interpolates configuration, so the rule that none
    of them interpolates the credential is worth pinning rather than assuming."""
    for gateway in (_gateway(base=""), _gateway(base="gw.example")):
        with pytest.raises(EngineUpstreamError) as excinfo:
            _build(_svc(devices=_Devices(ws_token="secret-tok"), gateway=gateway))
        assert "secret-tok" not in str(excinfo.value)


def test_a_malformed_provider_url_is_named_rather_than_a_500():
    """``urlsplit`` raises on this. The guard exists to produce a named error,
    so letting the parse failure out would defeat its whole purpose."""
    devices = _Devices(url="wss://[bad/proxypass/x")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_a_provider_relay_url_of_an_unknown_shape_is_refused():
    """Same guard as the ``/wsrelay/`` case: anything this endpoint cannot
    re-address onto ``/openapi/v1/bots/messages/ws/`` is an upstream error, not a passthrough."""
    devices = _Devices(url="wss://relay.example/route/xyz")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_only_the_origin_and_routing_prefix_change():
    """Everything past the provider's routing prefix is carried through as the
    provider wrote it; only the origin and that prefix are ours to change."""
    devices = _Devices(url="wss://proxy.example/proxypass/tgt/api/openclaw/ws")
    result = _build(_svc(devices=devices))
    assert result.sockets[0].url == (
        "wss://gw.example/openapi/v1/bots/messages/ws/tgt/api/openclaw/ws?x-proxypass-token=tok"
    )


def test_local_devices_are_reached_directly_without_a_credential():
    """The gateway routes to the hop behind it, which cannot reach a device on
    the caller's own machine — and there is no proxy to authenticate to."""
    devices = _Devices(type="local", target="127.0.0.1:20003")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == "ws://127.0.0.1:20003/api/openclaw/ws"
    assert "x-proxypass-token" not in url


def test_a_local_device_does_not_need_a_gateway_configured():
    devices = _Devices(type="local", target="127.0.0.1:20003")
    result = _build(_svc(devices=devices, gateway=_gateway(base="")))
    assert result.sockets[0].url == "ws://127.0.0.1:20003/api/openclaw/ws"


def test_no_credential_publishes_no_query_string():
    """An empty ``?x-proxypass-token=`` would fail the handshake with nothing to
    diagnose from. Absent is published as absent, as it was when it was a
    header."""
    devices = _Devices(token="", ws_token="")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == "wss://gw.example/openapi/v1/bots/messages/ws/tgt/api/openclaw/ws"
    assert "?" not in url


def test_the_credential_is_percent_encoded():
    devices = _Devices(ws_token="a b&c=d")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url.endswith("?x-proxypass-token=a%20b%26c%3Dd")


def test_the_target_segment_is_not_percent_encoded():
    """``@`` and ``:`` are legal in a path segment and the hop behind the
    gateway matches the target raw."""
    devices = _Devices(target="ARCA_ARCA-SANDBOX-abc@0:20003")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert (
        "/openapi/v1/bots/messages/ws/ARCA_ARCA-SANDBOX-abc@0:20003/api/openclaw/ws"
        in url
    )


def test_a_local_ipv6_target_keeps_its_brackets():
    """``[::1]:20003`` is an authority, not a path segment — percent-encoding the
    brackets yields something no URL parser accepts. Singlebox reclassifies a
    ``::1`` binding as local, so this branch really does see one."""
    devices = _Devices(type="local", target="[::1]:20003")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == "ws://[::1]:20003/api/openclaw/ws"


@pytest.mark.parametrize(
    ("engine", "path"),
    [
        ("openclaw", "/api/openclaw/ws"),
        ("claude_code", "/api/claude_code/ws"),
        ("hermes", "/api/hermes/ws"),
    ],
)
def test_chat_path_follows_the_engine(engine, path):
    """An engine without a dedicated route falls back to the adapter's generic
    one, so a newly-added engine is reachable with no change here."""
    url = _build(_svc(bots=_Bots(engine))).sockets[0].url
    assert url.split("?")[0].endswith(path)


def test_only_a_chat_socket_is_offered():
    """Without a provider-issued A2A address, exactly the chat socket is
    offered — same list as before the a2a socket existed. A terminal socket
    was implemented and removed: the spec excludes an interactive shell on a
    tenant's device from v1 at any scope, and the a2a socket is additive, so
    a provider that names no A2A base changes nothing for its callers."""
    assert [s.kind for s in _build(_svc()).sockets] == ["chat"]


def test_an_a2a_socket_is_published_verbatim_when_the_provider_issues_one():
    """The provider is the only layer that knows where a browser can reach
    the engine's A2A face, so its URL is the whole truth: published as
    issued, re-addressed nowhere, appended with nothing. Rebuilding it from
    the chat socket instead is the gap this socket closes — that URL points
    at the gateway, which routes no agent-card path."""
    devices = _Devices(a2a_base_url="http://bot-7f3a-vc.stable.alipay.net:32196")
    sockets = _build(_svc(devices=devices)).sockets
    assert [s.kind for s in sockets] == ["chat", "a2a"]
    assert sockets[1].url == "http://bot-7f3a-vc.stable.alipay.net:32196"


def test_an_empty_a2a_address_offers_no_socket():
    """Blank is the provider's "nothing to hand out" answer and must not
    become a socket whose URL opens nothing."""
    devices = _Devices(a2a_base_url="")
    assert [s.kind for s in _build(_svc(devices=devices)).sockets] == ["chat"]


def test_credentialed_a2a_headers_are_not_added_to_ws():
    devices = _Devices(a2a_base_url="https://proxy.example/proxypass/tgt",
                       a2a_proxy_token="proxy-token")
    sockets = _build(_svc(devices=devices)).sockets
    assert sockets[0].headers == {}
    assert sockets[0].url == _build(_svc()).sockets[0].url
    assert sockets[1].headers == {"X-PROXYPASS-TOKEN": "proxy-token"}
    assert "proxy-token" not in repr(sockets[1])


def test_the_a2a_socket_is_offered_for_a_bare_target_provider_too():
    """The a2a socket hangs on the provider's answer, not on which branch the
    *chat* URL took: an ARCA-shaped provider (bare target, composed onto the
    gateway) carries the same A2A field as a relay one, and both publish it
    the same way. Covers the proxy-path logic, not just the relay shape."""
    devices = _arca(a2a_base_url="http://bot-arca-vc.stable.alipay.net:30203")
    sockets = _build(_svc(devices=devices)).sockets
    assert [s.kind for s in sockets] == ["chat", "a2a"]
    assert sockets[1].url == "http://bot-arca-vc.stable.alipay.net:30203"


def test_unbound_device_is_retryable_not_an_internal_error():
    with pytest.raises(EngineDeviceNotReadyError):
        _build(_svc(bindings=_Bindings(binding_id=None)))


def test_unavailable_device_is_not_ready():
    with pytest.raises(EngineDeviceNotReadyError):
        _build(_svc(devices=_Devices(available=False)))


def test_missing_routing_target_is_an_upstream_error_not_a_broken_url():
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=_Devices(target="")))


def test_expires_at_falls_back_to_the_ttl_when_the_provider_reports_none():
    from datetime import datetime, timedelta, timezone

    result = _build(_svc())
    expires = datetime.fromisoformat(result.expires_at)
    expected = datetime.now(timezone.utc) + timedelta(seconds=CONNECTION_TTL_SECONDS)
    assert abs((expires - expected).total_seconds()) < 60


def test_expires_at_prefers_the_providers_own_value():
    """The BaaS path ignores the requested TTL and decides server-side, so a
    locally computed expiry there describes a token that does not exist."""
    devices = _Devices(expires_at="2031-05-06T07:08:09Z")
    result = _build(_svc(devices=devices))
    assert result.expires_at == "2031-05-06T07:08:09+00:00"


def test_a_naive_provider_timestamp_is_read_as_utc():
    devices = _Devices(expires_at="2031-05-06T07:08:09")
    assert _build(_svc(devices=devices)).expires_at == "2031-05-06T07:08:09+00:00"


def test_an_unparseable_provider_value_is_not_published_verbatim():
    """``expires_at`` is contractually ISO 8601; garbage falls back to the
    computed bound rather than shipping a string clients cannot parse."""
    from datetime import datetime, timedelta, timezone

    devices = _Devices(expires_at="soon-ish")
    result = _build(_svc(devices=devices))
    expires = datetime.fromisoformat(result.expires_at)
    expected = datetime.now(timezone.utc) + timedelta(seconds=CONNECTION_TTL_SECONDS)
    assert abs((expires - expected).total_seconds()) < 60


def test_ws_credential_still_lives_only_in_url_and_rejects_http_headers():
    """Only A2A may carry HTTP headers; the WS wire shape stays unchanged."""
    from agentclaw.community.adapters.http.openapi_v1.engine_runtime.connection.schemas import (  # noqa: E501
        Socket,
    )
    socket = _build(_svc()).sockets[0]
    assert socket.headers == {}
    assert Socket(**dataclasses.asdict(socket)).model_dump() == {
        "kind": "chat", "url": socket.url,
    }
    with pytest.raises(ValueError, match="only supported for A2A"):
        Socket(kind="chat", url=socket.url, headers={"X-PROXYPASS-TOKEN": "wrong"})


def test_result_exposes_no_field_beside_the_url_to_compose_with():
    """The target and the credential do travel inside the URL — a browser can
    carry them nowhere else. What the result must not hand over is the *pieces*:
    a separate target, connection type, or token field would let a caller build
    an address of its own, which is the hand-off this surface replaces.

    ``a2a_withheld`` is pinned as an allowed exception: it is not address
    material but its inverse — a governance signal ordering the caller NOT to
    derive or reuse an A2A address (user-level gray release). ``transport_mode``
    set the precedent for non-material operational metadata."""
    result = _build(_svc())
    assert {f.name for f in dataclasses.fields(result)} == {
        "engine",
        "expires_at",
        "sockets",
        "transport_mode",
        "a2a_withheld",
    }
    assert {f.name for f in dataclasses.fields(result.sockets[0])} == {"kind", "url", "headers"}
    assert result.sockets[0].headers == {}


# ── the operator gate ─────────────────────────────────────────────────────


def test_a_service_bots_default_socket_addresses_its_draft_device():
    """A request naming no stage gets the DRAFT socket, exactly as before.

    The draft binding is read owner-scoped by ``bot_id``; the verify/online
    runtimes publishing produces live only in the publish records'
    ``ext.binding.{verify,online}``, addressed via ``stage=`` and resolved
    through the same rule the relay uses.
    """
    bindings, devices = _Bindings(), _Devices()
    result = _build(
        _svc(bots=_Bots(bot_type="service"), bindings=bindings, devices=devices)
    )

    assert [s.kind for s in result.sockets] == ["chat"]
    # The one binding consulted is the (bot_id, owner_id) draft binding.
    assert bindings.calls == [(BOT, OWNER)]


def test_a_public_service_bots_owner_keeps_their_socket():
    """The flip of the old shared-bot refusal: visibility no longer costs the
    owner their operator channel."""
    bindings, devices = _Bindings(), _Devices()
    result = _build(
        _svc(
            bots=_Bots(bot_type="service", public="1"),
            bindings=bindings,
            devices=devices,
        )
    )
    assert [s.kind for s in result.sockets] == ["chat"]


def test_a_non_operator_is_refused_before_a_device_is_touched():
    """A caller who is neither owner nor collaborator gets the same masked
    not-found an absent bot raises — refused at composition time, before the
    device service (whose own model would admit anyone to a *public* bot)
    could be consulted at all."""
    bindings = _Bindings(raises=AssertionError("must not be reached"))
    devices = _Devices()
    svc = _svc(bots=_Bots(public="1"), bindings=bindings, devices=devices)

    with pytest.raises(BotNotFoundError):
        _build(svc, caller_id="stranger")

    # Refused at composition time — no device call was made on the way out.
    assert devices.kwargs is None


def test_a_member_collaborator_is_served_the_socket():
    """The flip of the old collaborated-bot refusal: the team operates the
    bot, adjudicated per caller at member level or above."""
    collaborators = _Collaborators({(100, "u2"): PermissionLevel.MEMBER})
    result = _build(
        _svc(bots=_Bots(bot_type="service"), collaborators=collaborators),
        caller_id="u2",
    )
    assert [s.kind for s in result.sockets] == ["chat"]
    assert collaborators.calls == [(100, "u2", OWNER)]


def test_a_public_personal_bots_owner_keeps_their_socket():
    """Visibility is a property of the bot, not a penalty on its owner."""
    result = _build(_svc(bots=_Bots(public="1")))
    assert [s.kind for s in result.sockets] == ["chat"]


def test_public_visibility_grants_operation_to_no_one():
    """The audience of a public bot converses over the chat path; the
    operator channel stays with the owner and collaborators."""
    bindings = _Bindings(raises=AssertionError("must not be reached"))
    svc = _svc(bots=_Bots(public="1"), bindings=bindings)

    with pytest.raises(BotNotFoundError):
        _build(svc, caller_id="stranger")


def test_a_coding_apps_collaborator_is_served_the_socket():
    """A coding app takes collaborators while staying ``bot_type='personal'``
    — its team holds the operator channel from their own accounts."""
    collaborators = _Collaborators({(100, "u2"): PermissionLevel.ADMIN})
    result = _build(_svc(collaborators=collaborators), caller_id="u2")
    assert [s.kind for s in result.sockets] == ["chat"]


def test_an_unreadable_collaborator_lookup_refuses_rather_than_publishes():
    """The gate fails closed: a database blip must not admit a stranger."""

    class _Broken:
        def get_explicit_permission_level(self, *, bot, user_id, env=None):
            raise RuntimeError("collaborator service unavailable")

    bindings = _Bindings(raises=AssertionError("must not be reached"))
    svc = _svc(bindings=bindings, collaborators=_Broken())

    with pytest.raises(BotNotFoundError):
        _build(svc, caller_id="u2")


def test_the_owner_holds_their_socket_with_no_collaborator_row():
    """The owner needs no configured row; the level policy — including its
    DB-free owner short-circuit — is the real ``CollaboratorService``'s."""
    collaborators = _Collaborators()
    result = _build(_svc(collaborators=collaborators))
    assert [s.kind for s in result.sockets] == ["chat"]


def test_a_published_stage_socket_addresses_the_stage_binding():
    """``stage=online`` composes against the publish record's binding — never
    ``ac_bots.binding_id`` — through the same rule the relay uses. A draft
    fallback here would be the cross-stage leak the spec forbids."""
    from tests.community.core.engine_runtime.test_stage import _Record

    bindings = _Bindings(raises=AssertionError("the draft binding was read"))
    devices = _Devices()
    publish_repo = _PublishRepo(
        {100: [_Record({"binding": {"online": 77, "verify": 76}}, "success")]}
    )
    _build(
        _svc(
            bots=_Bots(bot_type="service"),
            bindings=bindings,
            devices=devices,
            publish_repo=publish_repo,
        ),
        stage="online",
    )
    assert devices.kwargs["binding_id"] == 77
    # Keyed on the primary key of the row the adjudication was proven against.
    assert [pk for pk, _ in publish_repo.calls] == [100]


def test_an_unknown_bot_type_is_refused_rather_than_assumed_personal():
    """The gate is an allowlist. A bot type this build has never heard of is
    not silently treated as the permissive case."""
    with pytest.raises(EngineBotTypeNotSupportedError):
        _build(_svc(bots=_Bots(bot_type="")))
    with pytest.raises(EngineBotTypeNotSupportedError):
        _build(_svc(bots=_Bots(bot_type="something-new")))


def test_a_personal_bot_still_gets_its_socket():
    result = _build(_svc(bots=_Bots(bot_type="personal")))
    assert [s.kind for s in result.sockets] == ["chat"]


def test_the_provider_is_asked_exactly_once():
    """One connection request must make one provider call.

    Resolving through ``DeviceContextResolver`` built full connection info —
    a blocking ``get_ws_info`` on the BaaS path — and then threw all of it away
    except the binding id, because the relay-mode lookup below fetches the URL
    and credential this endpoint actually publishes. Two 30-second timeouts for
    one answer.
    """
    bindings, devices = _Bindings(), _Devices()
    _build(_svc(bindings=bindings, devices=devices))

    # The binding is read from the repository, not built by a provider call...
    assert bindings.calls == [(BOT, OWNER)]
    # ...leaving the relay-mode lookup as the only provider round trip.
    assert devices.kwargs is not None
    assert devices.kwargs["binding_id"] == 42


# ── providers that hand back a bare routing target (ARCA) ─────────────────────


@pytest.mark.parametrize("kind", ["proxy", "arca"])
def test_a_bare_target_provider_gets_a_composed_gateway_url(kind):
    """The ARCA provider returns a target and a credential and no url. Composing
    one here is what makes the endpoint answer for those bots at all — before
    this branch existed every one of them was a 502.

    Both members of ``_PROXY_TARGET_TYPES`` are exercised, and against the same
    expected URL: the kind selects the branch and must not reach the output. The
    provider answers ``"proxy"`` today and ``"arca"`` is the ``device_provider``
    key the same device carries elsewhere, so a transposition in either literal
    is a silent 502 for a whole provider — this is what fails first if one is
    mistyped."""
    assert _build(_svc(devices=_arca(type=kind))).sockets[0].url == ARCA_URL


def test_a_composed_url_never_names_the_hop_behind_the_gateway():
    """The reason this endpoint exists. Composing must not become the way the
    engine proxy's address leaks out after re-addressing stopped leaking it."""
    url = _build(_svc(devices=_arca())).sockets[0].url
    # The *routing prefix*, with its slash — bare ``proxypass`` also matches the
    # credential parameter, which is named ``x-proxypass-token`` and belongs here.
    assert "proxypass/" not in url
    assert "agentclawproxy" not in url


def test_a_composed_target_segment_survives_verbatim():
    """The credential is a signature over the target string, and the proxy
    rejects a handshake whose url target disagrees with the claim — so
    percent-encoding ``@`` or ``:`` here would break every ARCA connection."""
    url = _build(_svc(devices=_arca())).sockets[0].url
    assert f"/openapi/v1/bots/messages/ws/{ARCA_TARGET}/api/openclaw/ws" in url
    assert "%40" not in url and "%3A" not in url


def test_a_composed_bracketed_target_keeps_its_brackets():
    """Same ``safe`` set as the local branch, so a target that is authority-like
    rather than a plain segment survives either way in."""
    devices = _arca(target="[::1]:20003")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url.startswith(
        "wss://gw.example/openapi/v1/bots/messages/ws/[::1]:20003/api/openclaw/ws"
    )


def test_a_composed_url_addresses_the_bots_own_engine():
    """The provider never sees ``path`` — the base ``get_device_connection`` does
    not forward it — so the engine path is this branch's to apply. Getting it
    wrong is not a 404 but a socket the engine closes with 4001."""
    devices = _arca()
    url = _build(_svc(bots=_Bots(engine="claude_code"), devices=devices)).sockets[0].url
    assert url.endswith(
        f"/{ARCA_TARGET}/api/claude_code/ws?x-proxypass-token={ARCA_TOKEN}"
    )


def test_a_composed_url_with_no_credential_publishes_no_query_string():
    devices = _arca(token="")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == (
        f"wss://gw.example/openapi/v1/bots/messages/ws/{ARCA_TARGET}/api/openclaw/ws"
    )
    assert "?" not in url


def test_a_composed_credential_is_percent_encoded():
    devices = _arca(token="a b&c=d")
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url.endswith("?x-proxypass-token=a%20b%26c%3Dd")


def test_composing_and_readdressing_agree_byte_for_byte():
    """The two branches reach the same published URL by different routes: one
    cuts the tail out of a provider's url, the other builds it from the target
    and path. They share a builder precisely so they cannot drift — this pins
    that they have not."""
    composed = _build(_svc(devices=_arca())).sockets[0].url
    readdressed = (
        _build(
            _svc(
                devices=_Devices(
                    type="baas",
                    target=ARCA_TARGET,
                    token=ARCA_TOKEN,
                    url=(
                        "wss://agentclawproxy-prod.example.com/proxypass/"
                        f"{ARCA_TARGET}/api/openclaw/ws"
                    ),
                )
            )
        )
        .sockets[0]
        .url
    )
    assert composed == readdressed == ARCA_URL


def test_a_provider_url_wins_over_composing_one():
    """Ordering, and the reason this fix is not a one-way door: a url the
    provider issued records a routing decision it made and we did not. Should a
    bare-target provider ever grow a relay mode, it is preferred here with no
    change — the composed branch simply stops being reached.

    The url deliberately points somewhere the composed branch never would, so
    the assertion can tell which branch answered.
    """
    devices = _arca(
        url="wss://agentclawproxy-prod.example.com/proxypass/ARCA_OTHER@1:20099/api/openclaw/ws"
    )
    url = _build(_svc(devices=devices)).sockets[0].url
    assert url == (
        "wss://gw.example/openapi/v1/bots/messages/ws/"
        f"ARCA_OTHER@1:20099/api/openclaw/ws?x-proxypass-token={ARCA_TOKEN}"
    )


def test_a_bare_target_provider_url_of_an_unknown_shape_is_still_refused():
    """The composed branch is not a fallback for a url that failed to parse.
    A provider that issued a shape we cannot re-address is a fault to name, not
    something to quietly route around by building our own."""
    devices = _arca(url="wss://relay.example/wsrelay/6f2a")
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=devices))


def test_an_unrecognised_connection_kind_is_named():
    """Not folded into the composed branch as a catch-all: a provider that was
    supposed to supply a url and did not has a bug, and composing something
    plausible for it would bury that bug in a handshake failure."""
    devices = _Devices(type="teclaw", target="TECLAW_x@4:20003", token="tok", url="")
    with pytest.raises(EngineUpstreamError) as excinfo:
        _build(_svc(devices=devices))
    assert "teclaw" in str(excinfo.value)


def test_the_unrecognised_kind_message_does_not_carry_the_credential():
    devices = _Devices(type="teclaw", target="t", token="secret-tok", url="")
    with pytest.raises(EngineUpstreamError) as excinfo:
        _build(_svc(devices=devices))
    assert "secret-tok" not in str(excinfo.value)


def test_a_composed_url_still_needs_a_routing_target():
    """The target guard runs before any branching, so it covers this branch too
    — and here it is the only thing standing between an empty target and
    ``…/bots/messages/ws//api/openclaw/ws``."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=_arca(target="")))


def test_an_unencodable_composed_target_is_named_rather_than_a_500():
    """A lone surrogate survives ``json.loads``, so a provider's response can
    carry one into this branch as easily as into the local one."""
    with pytest.raises(EngineUpstreamError):
        _build(_svc(devices=_arca(target="ARCA_x\ud800@0:20003")))


def test_a_composed_expiry_falls_back_to_the_requested_ttl():
    """ARCA reports no expiry, so the computed bound is what is published — and
    unusually it is exact rather than a guess: this endpoint asks for
    ``CONNECTION_TTL_SECONDS`` and the provider signs for precisely that."""
    from datetime import datetime, timedelta, timezone

    result = _build(_svc(devices=_arca(expires_at="")))
    expires = datetime.fromisoformat(result.expires_at)
    expected = datetime.now(timezone.utc) + timedelta(seconds=CONNECTION_TTL_SECONDS)
    assert abs((expires - expected).total_seconds()) < 60


def test_a_bare_target_provider_reporting_unavailable_is_not_ready():
    """The availability gate sits in ``build``, before any URL is composed, so it
    covers this branch by construction rather than by repetition. Pinned because
    "refused exactly as today, on every provider" is a spec criterion, and a
    future reordering could quietly compose a URL for a stopped sandbox."""
    devices = _arca(available=False, message="sandbox stopped")
    with pytest.raises(EngineDeviceNotReadyError):
        _build(_svc(devices=devices))


def test_released_online_socket_never_reaches_device_provider():
    from agentclaw.community.core.engine_runtime.errors import EngineStageNotLiveError
    from tests.community.core.engine_runtime.test_stage import _Record

    class ReleasedBindings(_Bindings):
        def get_by_id(self, binding_id):
            assert binding_id == 77
            return SimpleNamespace(id=binding_id, status="RELEASED")

    devices = _Devices()
    with pytest.raises(EngineStageNotLiveError):
        _build(_svc(
            bots=_Bots(bot_type="service"),
            bindings=ReleasedBindings(raises=AssertionError("draft fallback")),
            devices=devices,
            publish_repo=_PublishRepo({100: [_Record({"binding": {"online": 77}}, "success")]}),
        ), stage="online")
    assert devices.kwargs is None
