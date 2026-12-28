"""Shared transport lifecycle contract and WS/A2A isolation regressions."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.core.service.bot_run import (
    _async_chat_transport_base as _transport_base_module,
)
from secbaas.community.core.service.bot_run._async_chat_client import SessionState
from secbaas.community.core.service.bot_run._bot_a2a_client import A2aUnavailableError
from secbaas.community.core.service.bot_run._chat_errors import (
    ChatCredentialRefreshError,
)
from tests.utils.chat_transport import make_chat_client

from ._async_chat_interaction_support import (
    _claim_service_for,
    _make_exchange,
)

_WS_MODULE = "secbaas.community.core.service.bot_run._async_chat_client_ws"
_A2A_MODULE = "secbaas.community.core.service.bot_run._async_chat_client_a2a"


class _HandshakeClient:
    """Emit a frame inside connect, before it returns to the orchestrator.

    Deliberately expose no low-level `_event_handlers` registry: callback
    bridging must use the explicit contract, not another transport's internals.
    """

    def __init__(self, **kwargs):
        self.headers = dict(kwargs.get("headers") or {})
        self.callbacks = {}
        self.disconnect_callback = None
        self.connected = False
        self.server_info = {"server": {"host": "handshake-test"}}
        self.chat_send = AsyncMock(return_value={"ok": True})
        self.chat_inject = AsyncMock(return_value={"ok": True})
        self.chat_abort = AsyncMock(return_value={"ok": True})
        self.interaction_resolve = AsyncMock(return_value=_make_exchange())
        self.has_running_runs = False
        self.refresh_proxypass_token = MagicMock()

    def on_event(self, event, handler):
        self.callbacks[event] = handler

    def on_disconnect(self, handler):
        self.disconnect_callback = handler

    async def connect(self):
        assert set(self.callbacks) == {
            "chat",
            "agent",
            "error",
            "*",
            "interaction.requested",
            "interaction.resolved",
            "mode_transition.resolved",
        }
        assert self.disconnect_callback is not None
        self.callbacks["chat"](
            {
                "sessionKey": "handshake",
                "state": "final",
                "message": {"content": [{"text": "during connect"}]},
            }
        )
        self.connected = True
        return self.server_info

    async def close(self):
        self.connected = False


@pytest.mark.asyncio
@pytest.mark.parametrize("leg", ["ws", "grey-ws", "a2a", "fallback-ws"])
async def test_callbacks_bound_before_handshake(monkeypatch, leg):
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    if leg == "grey-ws":
        monkeypatch.setattr(
            f"{_A2A_MODULE}.BotA2aClient",
            MagicMock(side_effect=A2aUnavailableError("probe unavailable")),
        )
    else:
        monkeypatch.setattr(f"{_A2A_MODULE}.BotA2aClient", _HandshakeClient)
    acc = make_chat_client(
        uri="ws://host/ws",
        max_retries=0,
        transport_mode="off" if leg == "ws" else "grey",
    )
    try:
        if leg == "fallback-ws":
            await acc.connect()
            acc._sessions["handshake"] = state = SessionState()
            await acc._chat_transport._ensure_fallback()
        else:
            acc._sessions["handshake"] = state = SessionState()
            await acc.connect()
        assert state.chat_complete.is_set()
        assert state.content == "during connect"
    finally:
        await acc.close()


@pytest.mark.asyncio
async def test_ws_reconnect_binds_before_handshake(monkeypatch):
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    acc = make_chat_client(uri="ws://host/ws", max_retries=0)
    await acc.connect()
    acc._sessions["handshake"] = state = SessionState()
    acc.refresh_outbound_auth({"x-proxypass-token": "reconnect-placeholder"})
    acc._chat_transport._client.connected = False
    acc._max_retries = 1
    acc._retry_base_backoff = 0
    task = asyncio.create_task(acc._reconnect_loop())
    try:
        await asyncio.wait_for(state.chat_complete.wait(), timeout=1)
        assert state.content == "during connect"
        assert acc.transport_name == "v3-ws"
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "reconnect-placeholder"
        )
    finally:
        await acc.close()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode,leg", [("off", "main"), ("grey", "main"), ("on", "fallback")]
)
async def test_ws_operations_never_mint_or_receive_a2a_arguments(
    monkeypatch, mode, leg
):
    from secbaas.community.api.bot_interaction import InteractionResolution

    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    if mode == "grey":
        monkeypatch.setattr(
            f"{_A2A_MODULE}.BotA2aClient",
            MagicMock(side_effect=A2aUnavailableError("probe unavailable")),
        )
    else:
        monkeypatch.setattr(f"{_A2A_MODULE}.BotA2aClient", _HandshakeClient)
    minter = AsyncMock(side_effect=AssertionError("WS invoked an A2A minter"))
    resolution = InteractionResolution(kind="exec", decision="allow-once")
    service = _claim_service_for(resolution)
    acc = make_chat_client(
        uri="ws://host/ws",
        transport_mode=mode,
        max_retries=0,
        proxypass_token_minter=minter,
        interaction_service=service,
        headers={"x-proxypass-token": "old-placeholder"},
    )
    try:
        await acc.connect()
        acc.refresh_outbound_auth({"x-proxypass-token": "new-placeholder"})
        # Attachment fallback handshakes must see the refreshed snapshot.
        attachments = [{"type": "image"}] if leg == "fallback" else None
        await acc.send_message(
            "message", session_key="sk1", attachments=attachments, wait_result=False
        )
        await acc.inject_message(
            "injection", session_key="sk1", attachments=attachments
        )
        await acc.chat_abort(session_key="sk1", run_id="run1")
        await acc._dispatch_interaction_answer(
            session_key="sk1", interaction_id="int-1", deadline_ms=None
        )
        target = (
            acc._chat_transport.fallback_client
            if leg == "fallback"
            else acc._chat_transport._client
        )
        target.chat_send.assert_awaited_once()
        target.chat_inject.assert_awaited_once()
        target.chat_abort.assert_awaited_once_with(session_key="sk1", run_id="run1")
        target.interaction_resolve.assert_awaited_once_with(
            interaction_id="int-1", resolution=resolution
        )
        assert target.headers["x-proxypass-token"] == (
            "new-placeholder" if leg == "fallback" else "old-placeholder"
        )
        target.refresh_proxypass_token.assert_not_called()
        minter.assert_not_awaited()
    finally:
        await acc.close()


@pytest.mark.parametrize("event", ["chat", "agent", "error"])
@pytest.mark.parametrize("ignore_case", [False, True])
def test_fallback_terminal_prefers_exact_session(event, ignore_case):
    acc = make_chat_client(
        uri="ws://host/ws", transport_mode="on", ignore_case=ignore_case
    )
    strategy = acc._chat_transport
    strategy.routed_sessions.update({"a": "v3", "ab": "v3"})
    strategy.fallback_client = client = MagicMock()
    bridge = strategy._fallback_bridge(
        client, event, acc._event_bridge_snapshot()[event]
    )
    bridge({"sessionKey": "ab", "state": "error" if event == "error" else "final"})
    assert strategy.routed_sessions == {"a": "v3"}


# ==================== reconnect credential re-mint (ADR-0023) ====================


@pytest.mark.asyncio
async def test_ws_reconnect_remints_proxypass_token(monkeypatch):
    """A v3-ws main reconnect must present a freshly minted token.

    Regression: reconnect used to replay the construction-time snapshot,
    which is always rejected once the proxy token TTL has lapsed.
    """
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    minter = AsyncMock(return_value="fresh-token")
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "old-placeholder"
        )
        await acc._chat_transport.reconnect()
        minter.assert_awaited_once()
        assert acc._chat_transport._client.headers["x-proxypass-token"] == "fresh-token"
    finally:
        await acc.close()


@pytest.mark.asyncio
async def test_ws_reconnect_mint_failure_fails_fast_without_replay(monkeypatch, caplog):
    """A mint error fails the attempt; the stale token is never replayed.

    Negative counterexample for the fail-fast contract: replaying the
    construction-time snapshot after a refresh failure only trades the
    mint error for a deterministic HTTP 403 handshake rejection once the
    token TTL has lapsed (production evidence: fleet reconnect bursts
    under sandbox maintenance all failed 403 after a refresh failure).
    """
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    minter = AsyncMock(side_effect=RuntimeError("mint backend down"))
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        established = acc._chat_transport._client
        with caplog.at_level(logging.WARNING, logger="core-bot-run"):
            with pytest.raises(ChatCredentialRefreshError):
                await acc._chat_transport.reconnect()
        minter.assert_awaited_once()
        # No wire handshake was attempted: the established client was
        # neither replaced nor marked connected by a stale-Token replay.
        assert acc._chat_transport._client is established
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "old-placeholder"
        )
        assert "proxypass re-mint on reconnect failed" in caplog.text
        assert "not replayed" in caplog.text
    finally:
        await acc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("minted", ["", None])
async def test_ws_reconnect_empty_mint_keeps_last_known_token(monkeypatch, minted):
    """Empty/None mint results (direct or credential-less targets) are kept."""
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    minter = AsyncMock(return_value=minted)
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        await acc._chat_transport.reconnect()
        minter.assert_awaited_once()
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "old-placeholder"
        )
    finally:
        await acc.close()


@pytest.mark.asyncio
async def test_ws_reconnect_mint_timeout_fails_fast_and_bounded(monkeypatch, caplog):
    """A hanging mint is bounded and the attempt fails on the refresh."""
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    monkeypatch.setattr(_transport_base_module, "_MINT_TIMEOUT_SECONDS", 0.01)

    async def _hang():
        await asyncio.sleep(60)

    minter = AsyncMock(side_effect=_hang)
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        with caplog.at_level(logging.WARNING, logger="core-bot-run"):
            with pytest.raises(ChatCredentialRefreshError):
                await asyncio.wait_for(acc._chat_transport.reconnect(), timeout=5)
        minter.assert_awaited_once()
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "old-placeholder"
        )
        assert "proxypass re-mint on reconnect failed" in caplog.text
    finally:
        await acc.close()


@pytest.mark.asyncio
async def test_ws_reconnect_without_minter_is_unchanged(monkeypatch):
    """Without an injected minter a reconnect adds no mint step."""
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
    )
    try:
        await acc.connect()
        await acc._chat_transport.reconnect()
        assert acc.transport_name == "v3-ws"
        assert (
            acc._chat_transport._client.headers["x-proxypass-token"]
            == "old-placeholder"
        )
        assert acc._chat_transport._proxypass_token_minter is None
    finally:
        await acc.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["grey", "on"])
async def test_a2a_main_reconnect_remints_proxypass_token(monkeypatch, mode):
    """A2A-mode main reconnects re-mint regardless of the selected leg."""
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    if mode == "grey":
        monkeypatch.setattr(
            f"{_A2A_MODULE}.BotA2aClient",
            MagicMock(side_effect=A2aUnavailableError("probe unavailable")),
        )
    else:
        monkeypatch.setattr(f"{_A2A_MODULE}.BotA2aClient", _HandshakeClient)
    minter = AsyncMock(return_value="fresh-token")
    acc = make_chat_client(
        uri="ws://host/ws",
        transport_mode=mode,
        headers={"x-proxypass-token": "old-placeholder"},
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        await acc._chat_transport.reconnect()
        minter.assert_awaited_once()
        assert acc._chat_transport._client.headers["x-proxypass-token"] == "fresh-token"
    finally:
        await acc.close()


# ==================== refresh-failure terminal classification (ADR-0023) ====================


@pytest.mark.asyncio
async def test_loop_refresh_failure_reports_abandoned_not_exhausted(
    monkeypatch, caplog
):
    """A pure refresh failure terminates at WARNING without the exhausted ERROR.

    The "All N reconnect attempts exhausted, giving up" ERROR signature is
    reserved for budget that was consumed by wire handshakes: misreporting
    a credential-refresh outage as a rejected reconnect hides the real
    cause (target sandbox not serving) behind a misleading proxy 403.
    """
    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    minter = AsyncMock(side_effect=RuntimeError("mint backend down"))
    acc = make_chat_client(
        uri="ws://host/ws",
        headers={"x-proxypass-token": "old-placeholder"},
        max_retries=1,
        retry_base_backoff=0,
        proxypass_token_minter=minter,
    )
    try:
        await acc.connect()
        acc._chat_transport._client.connected = False
        with caplog.at_level(logging.WARNING, logger="core-bot-run"):
            acc._notify_disconnect()
            await asyncio.sleep(0.05)
            assert acc._reconnecting is False
        assert "reconnect attempts exhausted" not in caplog.text
        assert (
            "Reconnect abandoned: no fresh proxypass credential available"
            in caplog.text
        )
    finally:
        await acc.close()


@pytest.mark.asyncio
async def test_loop_wire_failure_still_reports_exhausted_error(monkeypatch, caplog):
    """A rejected wire handshake keeps the pre-existing exhausted ERROR."""

    class _RejectedClient(_HandshakeClient):
        async def connect(self):
            raise RuntimeError("server rejected WebSocket connection: HTTP 403")

    monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _HandshakeClient)
    acc = make_chat_client(
        uri="ws://host/ws",
        max_retries=1,
        retry_base_backoff=0,
    )
    try:
        await acc.connect()
        monkeypatch.setattr(f"{_WS_MODULE}.BotWebSocketClient", _RejectedClient)
        acc._chat_transport._client.connected = False
        with caplog.at_level(logging.WARNING, logger="core-bot-run"):
            acc._notify_disconnect()
            await asyncio.sleep(0.05)
            assert acc._reconnecting is False
        assert "reconnect attempts exhausted" in caplog.text
        assert "Reconnect abandoned" not in caplog.text
    finally:
        await acc.close()
