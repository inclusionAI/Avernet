"""The engine-WebSocket chat transport (moved verbatim out of ``host_chat``).

Everything between the bot platform and the engine's WebSocket: the bounded
chat bridge (one worker per concurrent chat the pod may carry), the session
reset prelude, ``chat.send`` framing, and the receive-loop deadline that a
per-run ``bot_chat_timeout_seconds`` and the deployment default both resolve
into.

An acknowledged, explicitly addressed continuation can reattach to its
original run on disconnect. The ticket stays in this worker for this call.
"""
from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import json
import ssl
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

from agentclaw.community.log import get_logger

from .base import (
    ChatRefusedError,
    ChatTimeoutError,
    ChatTransport,
    ChatUnavailableError,
    SessionMode,
)

if TYPE_CHECKING:
    from agentclaw.community.core.agentswarm.domain.models import BotId

logger = get_logger("agentswarm")

#: Stamped into every ``[chat][leg]`` log line so a single grep answers "which
#: transport did this run's chat take". Must stay distinct from the BaaS
#: channel's value (``baas_gateway``).
_TRANSPORT_NAME = "engine_ws"

# Upper bound on one engine chat round trip. It follows the swarm's own
# per-attempt task budget (``orchestration.per_attempt_timeout``, 1800s
# after the durable-persona raise; setup 900 + chat 1800 = 2700 still fits
# the 3600s slice room): a long-running coding/review turn may legitimately
# need the whole attempt budget, so capping the bridge at the old 300s
# slice cadence killed healthy chats mid-turn and burned the retry budget
# on fresh personas + fresh authorization gates. Keeps the blocked bridge
# thread from waiting forever on a hung engine WebSocket, and bounds every
# receive slice in the recv loop so a cancelled chat unwinds within one
# slice even while a socket recv hangs.
_CHAT_TIMEOUT_SECONDS = 1800.0

# One receive slice inside the recv loop. Each slice sits well under the
# conversation deadline; the loop re-checks the shared cancel event every
# slice, so a chat cancelled from the asyncio side unwinds within one
# slice of the set() rather than after the full remaining deadline.
_RECV_SLICE_SECONDS = 1.0
_RESUME_BACKOFF_SECONDS = 1.0

# Upper bound on one sessions.reset round (send + consuming its res),
# the fresh-conversation prelude before every chat.send. The reset is
# deliberately fail-soft: a slow or broken answer only warns — a
# reset that never completes must not hold the chat leg (or its bridge
# worker) hostage; the receive slices inside keep it cooperative with
# the shared cancel event just like the chat loop.
_SESSION_RESET_SECONDS = 10.0
# Upper bound on the ``POST /api/sessions`` call that binds an agent's 独立模型
# to its session before chat.send. Same fail-soft posture as the reset: a slow
# engine must not hold the leg hostage when the reply can still be served on
# the session's existing model.
_SESSION_MODEL_SECONDS = 10.0
# One worker per concurrent engine chat the pod may carry: the default for
# direct construction; the composition root sizes the bridge from
# ``agentswarm.executor.max_platform_workers``.
_DEFAULT_MAX_PLATFORM_WORKERS = 4

# Default size of the pool that carries the SHORT platform legs (create,
# status, delete). These legs hold a thread for seconds, not minutes, so a
# small pool covers far more callers than the chat bridge does — but it must
# still be a pool of its own, or a saturated chat bridge starves bot creation.
_DEFAULT_PLATFORM_LEG_WORKERS = 32

# Engine chat transport: the in-pod adapter channel and its zero-check
# machine-caller token (OPEN_API:<kind>:<app>; no certified token, and the
# check itself fails open on its own infrastructure errors).
_ENGINE_WS_PORT = 20003
_ENGINE_WS_PATH = "/api/openclaw/ws"
_ZERO_CHECK_OPEN_API_TOKEN = "OPEN_API:app:agentswarm"

# Conversation addressing for a chat whose caller carries none: the
# engine-served fixed session. The engine only serves sessions it knows
# (a chat.send on a novel key is refused with no events), so the
# reset-before-chat prelude resets this same key — the engine's blessed
# fresh-conversation mechanism — instead of minting per-attempt keys.
_DEFAULT_SESSION_KEY = "agent:main:default"


# Module-scoped chat bridge (async-run-and-resume D-B): one bounded pool
# whose workers carry sync ``BotPlatform.chat`` legs (one asyncio.run loop
# per chat) off the swarm's event loop. Workers return to the pool after
# every chat — cancelled or timed-out legs included — so repeated timeouts
# cannot grow the live thread set past ``max_platform_workers``; the pool
# only ever shuts down at process exit (atexit -> ``shutdown_chat_bridge``).
# The laziness lives inside a holder instance, not module globals: the
# lazy double-checked-locking singleton shape is forbidden by
# tests/community/architecture/test_no_dcl_singletons.
class _Bridge:
    """First-use-created bounded thread pool; size pinned before it ever runs.

    Two separate instances exist on purpose. Chat legs hold a thread for up to
    ``bot_chat_timeout_seconds`` (minutes to half an hour), while create /
    status / delete legs hold one for seconds. Sharing a single pool let a
    saturated chat bridge starve bot creation — the exact stall that made a
    burst of spawns time out in ``setup_timeout``. Separate pools keep the two
    workloads from consuming each other's capacity.
    """

    def __init__(self, default_max_workers: int, thread_name_prefix: str) -> None:
        self._lock = threading.Lock()
        self._default_max_workers = default_max_workers
        self._thread_name_prefix = thread_name_prefix
        self._max_workers: int | None = None
        self._executor: concurrent.futures.ThreadPoolExecutor | None = None

    def set_max_workers(self, max_workers: int) -> None:
        """Called from ``AvernetBotPlatform.__init__`` (the DI provider passes
        the deployment's executor limits); first call wins."""
        with self._lock:
            if self._executor is None:
                self._max_workers = max(1, int(max_workers))

    def executor(self) -> concurrent.futures.ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = concurrent.futures.ThreadPoolExecutor(
                    max_workers=self._max_workers or self._default_max_workers,
                    thread_name_prefix=self._thread_name_prefix,
                )
            return self._executor

    def shutdown(self) -> None:
        """Process-exit close hook; during operation nothing calls this:
        workers return to the pool after every leg, cancelled or not."""
        with self._lock:
            executor, self._executor = self._executor, None
            self._max_workers = None
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)


_CHAT_BRIDGE = _Bridge(
    _DEFAULT_MAX_PLATFORM_WORKERS, "agentswarm-chat")
_PLATFORM_BRIDGE = _Bridge(
    _DEFAULT_PLATFORM_LEG_WORKERS, "agentswarm-platform")


class RunBridges:
    """The chat + platform pools belonging to ONE run.

    Pools are per run, not per pod. A shared pool let one run's chat legs —
    each of which can hold a thread for up to bot_chat_timeout_seconds — occupy
    every thread and starve every other run on the pod, including their bot
    creation. Per-run pools cap each run at its own ``max_width`` regardless of
    what its neighbours are doing, at the cost of
    ``runs * max_width * 2`` threads in the worst case.

    Both pools are created lazily and shut down by :meth:`close`, which the
    worker calls when the run's slice ends.
    """

    def __init__(self, max_workers: int, run_id: str = "") -> None:
        self._max_workers = max(1, int(max_workers))
        suffix = run_id[:8] if run_id else "adhoc"
        self._chat = _Bridge(
            self._max_workers, f"agentswarm-chat-{suffix}")
        self._platform = _Bridge(
            self._max_workers, f"agentswarm-platform-{suffix}")
        self._closed = False

    def chat_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        return self._chat.executor()

    def platform_executor(self) -> concurrent.futures.ThreadPoolExecutor:
        return self._platform.executor()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._chat.shutdown()
        self._platform.shutdown()


#: Registry of live per-run bridges. The worker registers one when it starts a
#: run's slice and closes it when the slice ends; the subagent looks its own up
#: by run_id. A caller with no registration (embedded uses, tests, maintenance
#: legs) falls back to the pod-wide pools below.
_RUN_BRIDGES: dict[str, RunBridges] = {}
_RUN_BRIDGES_LOCK = threading.Lock()


def open_run_bridges(run_id: str, max_workers: int) -> RunBridges:
    """Register (and return) the pools for one run."""
    with _RUN_BRIDGES_LOCK:
        existing = _RUN_BRIDGES.get(run_id)
        if existing is not None:
            return existing
        bridges = RunBridges(max_workers, run_id)
        _RUN_BRIDGES[run_id] = bridges
        return bridges


def close_run_bridges(run_id: str) -> None:
    """Shut down and forget the pools for one run."""
    with _RUN_BRIDGES_LOCK:
        bridges = _RUN_BRIDGES.pop(run_id, None)
    if bridges is not None:
        bridges.close()


def run_bridges(run_id: str) -> RunBridges | None:
    with _RUN_BRIDGES_LOCK:
        return _RUN_BRIDGES.get(run_id)


class EngineRunBridges:
    """``RunBridgeProtocol`` over this module's registry.

    The registry above and the subagent that reads it stay where they are; this
    adapter exists so the worker (core) can open and close a run's pools
    without importing the transport module, which the layering rules forbid.
    Bound by the composition root and passed in as ``run_bridges``.
    """

    def open(self, run_id: str, max_workers: int) -> None:
        open_run_bridges(run_id, max_workers)

    def close(self, run_id: str) -> None:
        close_run_bridges(run_id)


#: The pod-wide defaults, used when a caller has no run context (embedded uses,
#: tests, and the maintenance legs that never chat).
def set_chat_bridge_max_workers(max_workers: int) -> None:
    _CHAT_BRIDGE.set_max_workers(max_workers)


def set_platform_bridge_max_workers(max_workers: int) -> None:
    _PLATFORM_BRIDGE.set_max_workers(max_workers)


def chat_bridge_executor() -> concurrent.futures.ThreadPoolExecutor:
    return _CHAT_BRIDGE.executor()


def platform_bridge_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Pool for the short BotPlatform legs: create, status, delete."""
    return _PLATFORM_BRIDGE.executor()


def shutdown_chat_bridge() -> None:
    """Shut down the pod-wide pools and every live per-run pair."""
    with _RUN_BRIDGES_LOCK:
        live = list(_RUN_BRIDGES.values())
        _RUN_BRIDGES.clear()
    for bridges in live:
        bridges.close()
    _CHAT_BRIDGE.shutdown()
    _PLATFORM_BRIDGE.shutdown()


atexit.register(shutdown_chat_bridge)


class ChatLegMixin(ChatTransport):
    """The engine chat leg of ``AvernetBotPlatform`` (see ``host.py``):
    sync-out by the BotPlatform SPI contract, async-in over the bridge
    worker's own loop, deadline-bounded by ``_CHAT_TIMEOUT_SECONDS`` —
    or the per-call ``timeout_seconds`` the run options resolved.

    ``session_mode`` is honoured: ``FRESH`` (the default) resets the
    conversation before sending, which is this channel's blessed way to start
    over, while ``CONTINUE`` with a ``session_key`` skips that reset so the
    leg carries on the conversation the key names. A replay always asks for
    ``FRESH``, so the history-isolation guarantee is unchanged; only a
    deliberate follow-up (an eval retry) opts out. ``tenant`` is part of the
    seam's signature and is still ignored here: this channel selects no
    credential by tenant.
    """

    def chat(self, bot_id: BotId, message: str, owner_id: str = "",
             session_mode: SessionMode = SessionMode.FRESH,
             session_key: str | None = None,
             cancel_event: threading.Event | None = None,
             timeout_seconds: float | None = None,
             tenant: str = "",
             model: str | None = None) -> str:
        # Sync-out by SPI contract; async-in in the bridge worker that
        # carries this call: the engine leg runs its own asyncio.run loop
        # here and every wait inside it is bounded — the recv loop's
        # deadline and receive slices, either of which (or the caller's
        # cancel_event) unwinds the worker back to the bridge pool
        # instead of abandoning it. ``timeout_seconds`` is the per-call
        # deadline from the run's own options; absent, the platform's
        # deployment-configured default (executor.bot_chat_timeout_seconds)
        # governs.
        owner = (owner_id or "").strip()
        if not owner:
            raise ChatRefusedError(
                "provisioning requires the run's authenticated owner "
                "(per-call owner_id); no ambient identity exists"
            )
        deadline = (float(timeout_seconds)
                    if timeout_seconds is not None
                    else self._chat_timeout_seconds)
        # Transport identification. Both channels log the same ``[chat][leg]``
        # line shape with a different ``transport=`` value, so an operator can
        # tell from one log line which path a run's chat actually took — the
        # switch is configuration, and neither channel otherwise announces
        # itself on the success path.
        logger.info(
            "[agentswarm][chat][leg] transport=%s start bot=%s owner=%s "
            "session_mode=%s timeout=%.0fs chars=%d",
            _TRANSPORT_NAME, bot_id, owner, session_mode.value, deadline,
            len(message),
        )
        started = time.monotonic()
        try:
            reply = asyncio.run(self._chat_once(
                bot_id, message, owner, session_key, cancel_event,
                timeout_seconds=deadline, model=model,
                session_mode=session_mode))
        except TimeoutError as exc:
            logger.warning(
                "[agentswarm][chat][leg] transport=%s timeout bot=%s "
                "owner=%s elapsed=%.1fs",
                _TRANSPORT_NAME, bot_id, owner, time.monotonic() - started,
            )
            raise ChatTimeoutError(
                f"engine chat for bot {bot_id} did not finish within "
                f"{deadline:.0f}s"
            ) from exc
        except Exception as exc:
            # Includes ChatUnavailableError (no runtime binding) and any
            # connection failure. Logged at warning because a leg that raised
            # is exactly the thing the operator is looking for when asking
            # "which path broke".
            logger.warning(
                "[agentswarm][chat][leg] transport=%s failed bot=%s owner=%s "
                "elapsed=%.1fs error=%s: %s",
                _TRANSPORT_NAME, bot_id, owner, time.monotonic() - started,
                type(exc).__name__, exc,
            )
            raise
        logger.info(
            "[agentswarm][chat][leg] transport=%s done bot=%s owner=%s "
            "elapsed=%.1fs chars=%d",
            _TRANSPORT_NAME, bot_id, owner, time.monotonic() - started,
            len(reply or ""),
        )
        return reply

    @property
    def chat_timeout_seconds(self) -> float:
        """The deployment-configured chat deadline — the fallback the
        per-run options resolve against."""
        return self._chat_timeout_seconds

    def _engine_endpoint(self, bot_id: BotId, owner: str) -> tuple[str, str]:
        """Resolve the bot's chat endpoint via BaaS ws-info.

        The sandbox proxy only resolves targets the BaaS provider registry
        knows (bot-uuid-minted targets close the WS 1008 in proxypass_ws),
        so the connection pair always comes from the canonical
        ``/api/v1/bots/{uuid}/ws-info`` resolution — never minted here.
        """
        bot = self._bot_repo.get_by_id_and_entity(bot_id, owner)
        if bot is None:
            raise ChatUnavailableError(f"bot {bot_id} not found for chat")
        bot_uuid = (bot.get("device_id") or "").strip()
        if not bot_uuid:
            raise ChatUnavailableError(
                f"bot {bot_id} has no runtime binding to chat through"
            )
        try:
            info = self._baas_service.get_ws_info_by_bot_uuid(
                bot_uuid=bot_uuid,
                port=_ENGINE_WS_PORT,
                path=_ENGINE_WS_PATH,
            )
        except Exception as exc:
            logger.warning(
                "[agentswarm][host-platform] baas ws-info failed for "
                "bot=%s uuid=%s: %s", bot_id, bot_uuid, exc,
            )
            raise ChatUnavailableError(
                f"bot {bot_id} has no runtime binding to chat through"
            ) from exc
        ws_url = (getattr(info, "ws_url", "") or "").strip()
        token = (getattr(info, "token", "") or "").strip()
        if not ws_url or not token:
            raise ChatUnavailableError(
                f"bot {bot_id} has no runtime binding to chat through"
            )
        return ws_url, token

    async def _chat_once(self, bot_id: BotId, message: str, owner: str,
                         session_key: str | None,
                         cancel_event: threading.Event | None,
                         timeout_seconds: float | None = None,
                         model: str | None = None,
                         session_mode: SessionMode = SessionMode.FRESH,
                         ) -> str:
        ws_url, token = self._engine_endpoint(bot_id, owner)
        ws = await self._connect_engine(ws_url, token)
        try:
            # Model-before-chat: the engine pins a model when it creates a
            # session, and a chat.send cannot switch it. Bind the agent's
            # 独立模型 first, on the same engine the socket talks to; absent a
            # model the Bot's own configured one stands. Fail-soft like the
            # reset below.
            if model:
                await self._apply_session_model(
                    (ws_url, token), session_key or _DEFAULT_SESSION_KEY,
                    model, cancel_event)
            # Reset-before-chat: the upcoming chat.send addresses one
            # session key, and the engine's blessed fresh-conversation
            # mechanism is sessions.reset on that key — a retried or
            # respawned leg must not inherit the orphaned turn's history.
            # A CONTINUE leg is the deliberate exception: an eval retry must
            # keep what the graded answer established, so it sends into the
            # conversation as it stands. Every replay asks for FRESH, so the
            # isolation this protects is still guaranteed where it matters.
            # Fail-soft inside: a failed reset only warns and the chat
            # proceeds.
            if session_mode is not SessionMode.CONTINUE:
                await self._reset_session(
                    ws, session_key or _DEFAULT_SESSION_KEY, cancel_event)

            async def reconnect() -> Any:
                # Refresh the handshake credential after a potentially long run.
                return await self._connect_engine_once(*self._engine_endpoint(bot_id, owner))

            return await self._chat_send(
                ws, message, token, session_key, cancel_event,
                timeout_seconds=timeout_seconds,
                reconnect=reconnect if session_mode is SessionMode.CONTINUE and session_key else None)
        finally:
            await ws.close()

    async def _reset_session(self, ws, session_key: str,
                             cancel_event: threading.Event | None) -> None:
        """One fail-soft ``sessions.reset`` round for the conversation the
        upcoming chat.send will address. The whole round trip is bounded
        (``asyncio.wait_for`` over ``_SESSION_RESET_SECONDS``); on timeout,
        transport error, or a refused reset the reset is abandoned with a
        warning and the chat proceeds — prior-turn context may be
        inherited, which is an answer quality risk, never a liveness one.
        A cancelled chat unwinds the round quietly: its caller stopped
        waiting, so there is nothing left to reset for.

        Known discrepancy, deliberately not fixed here: this frame carries the
        session under ``key``, while BaaS's own client
        (``_bot_websocket_client.session_reset``) sends ``sessionKey``. If the
        engine only accepts the latter, this reset has always been failing
        silently inside the fail-soft wrapper above. Fixing it would change
        this channel's behaviour, which the extraction that introduced this
        module forbids; it is tracked separately.
        """
        reset_id = str(uuid.uuid4())
        reset_frame = {
            "type": "req",
            "id": reset_id,
            "method": "sessions.reset",
            "params": {
                "key": session_key,
                "x-iam-token": _ZERO_CHECK_OPEN_API_TOKEN,
            },
        }
        try:
            await asyncio.wait_for(
                self._reset_session_round(ws, reset_frame, reset_id,
                                          cancel_event),
                timeout=_SESSION_RESET_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[agentswarm][host-platform] session reset failed; chat "
                "proceeds, prior-turn context may be inherited "
                "(session=%s): %s", session_key, exc,
            )

    async def _reset_session_round(self, ws, reset_frame: dict,
                                   reset_id: str,
                                   cancel_event: threading.Event | None
                                   ) -> None:
        """Send one sessions.reset frame and consume its res. The recv
        wait runs in the chat's receive slices so a cancelled chat unwinds
        the reset within one slice; frames that are not this reset's res
        (stale events, unrelated responses) are ignored until it lands or
        the outer bound fires."""
        await ws.send(json.dumps(reset_frame))
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return
            try:
                raw = await asyncio.wait_for(
                    ws.recv(), timeout=_RECV_SLICE_SECONDS)
            except asyncio.TimeoutError:
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if data.get("type") != "res" or data.get("id") != reset_id:
                continue
            if not data.get("ok", False):
                payload = data.get("payload")
                raise ChatRefusedError(
                    f"engine refused the reset: {payload!r}")
            return

    async def _apply_session_model(self, endpoint: tuple[str, str],
                                   session_key: str, model: str,
                                   cancel_event: threading.Event | None
                                   ) -> None:
        """Bind ``model`` to the conversation the upcoming chat.send addresses.

        The engine pins a model when it *creates* a session — a chat.send
        cannot switch one, and a WS ``sessions.patch`` is refused. BaaS gets
        this right by calling the engine's HTTP ``POST /api/sessions`` with
        the model before it sends (``_materialize_session``); this leg skips
        BaaS entirely, so it makes the same call itself on the same proxypass
        target. Creation is idempotent engine-side: an existing key keeps its
        model rather than being rebuilt.

        Fail-soft. A refused or slow call only warns — the chat then runs on
        whatever model the session already carries, which is an answer-quality
        risk, never a liveness one.
        """
        try:
            await asyncio.wait_for(
                self._create_session_with_model(
                    endpoint, session_key, model),
                timeout=_SESSION_MODEL_SECONDS,
            )
            logger.info(
                "[agentswarm][host-platform] session model bound "
                "(session=%s model=%s)", session_key, model,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "[agentswarm][host-platform] session model bind failed; chat "
                "proceeds on the session's existing model "
                "(session=%s model=%s): %s", session_key, model, exc,
            )

    async def _create_session_with_model(self, endpoint: tuple[str, str],
                                         session_key: str, model: str) -> None:
        """Bind ``model`` onto the addressed session via the engine's update API.

        ``POST /api/sessions`` only CREATEs: for a key that already exists it is
        idempotent and ignores the model, which silently left every provisioned
        bot running the platform default. The bot's session exists before this
        leg runs, so the model has to be patched on: ``/{key}/update`` reaches
        the engine's ``sessions.patch`` and is the route for a session that is
        already there.

        Path, host and credential all derive from the socket's own proxypass
        target, so this reaches the same sandbox the chat leg talks to.
        """
        import httpx

        ws_url, token = endpoint
        parsed = urlsplit(ws_url)
        scheme = "https" if parsed.scheme in ("wss", "https") else "http"
        # Everything before the engine's own path is the proxypass target —
        # that prefix is what routes to this bot's sandbox.
        prefix = parsed.path.rsplit("/api/", 1)[0]
        update_url = urlunsplit(
            (scheme, parsed.netloc,
             f"{prefix}/api/sessions/{session_key}/update", "model=" + model, "")
        )
        async with httpx.AsyncClient(timeout=_SESSION_MODEL_SECONDS) as client:
            resp = await client.post(
                update_url, headers={"x-proxypass-token": token},
            )
        if resp.status_code >= 400:
            raise ChatRefusedError(
                f"engine refused the session model update ({resp.status_code}): "
                f"{resp.text[:200]}"
            )

    async def _connect_engine(self, ws_url: str, token: str) -> Any:
        """Connect+handshake with bounded retry (15/30/60s)."""
        for i in range(4):
            try:
                return await self._connect_engine_once(ws_url, token)
            except ConnectionError as e:
                if i == 3:
                    raise
                logger.warning("[agentswarm][host] engine connect %d/4: %s", i + 1, e)
                await asyncio.sleep(15.0 * (2 ** i))

    async def _connect_engine_once(self, ws_url: str, token: str) -> Any:
        import websockets

        ssl_context = None
        if ws_url.startswith("wss://"):
            ssl_context = ssl.create_default_context()
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE
        try:
            ws = await asyncio.wait_for(
                websockets.connect(
                    ws_url,
                    additional_headers={"x-proxypass-token": token},
                    ssl=ssl_context,
                    max_size=2 * 1024 * 1024,
                ),
                timeout=30,
            )
        except Exception as e:
            raise ConnectionError(
                f"engine websocket connect failed ({ws_url}): {e}"
            ) from e

        connect_frame = {
            "type": "req",
            "id": str(uuid.uuid4()),
            "method": "connect",
            "params": {
                "minProtocol": 3,
                "maxProtocol": 3,
                "client": {
                    "id": "cli",
                    "version": "1.0.0",
                    "platform": "MacIntel",
                    "mode": "cli",
                },
                "role": "operator",
                "x-moltis-mcp-token": token,
                "scopes": [
                    "operator.admin",
                    "operator.read",
                    "operator.write",
                ],
            },
        }
        try:
            await ws.send(json.dumps(connect_frame))
            raw = await asyncio.wait_for(ws.recv(), timeout=10)
            resp = json.loads(raw)
            if not resp.get("ok", False):
                await ws.close()
                raise ConnectionError(
                    f"engine handshake failed: "
                    f"{resp.get('error', {}).get('message', 'unknown error')}"
                )
            return ws
        except asyncio.CancelledError:
            await ws.close()
            raise
        except ConnectionError:
            raise
        except Exception as e:
            await ws.close()
            raise ConnectionError(f"engine handshake failed: {e}") from e

    async def _chat_send(self, ws, message: str, token: str,
                         session_key: str | None,
                         cancel_event: threading.Event | None,
                         timeout_seconds: float | None = None,
                         reconnect: Callable[[], Awaitable[Any]] | None = None) -> str:
        """One chat.send round: the adapter's zero-check gate requires an
        x-iam-token on every frame. OPEN_API:<kind>:<app> is the form it
        accepts for machine callers (no certified token; the check fails
        open on its own infrastructure errors). ``session_key`` names a
        known engine conversation — the engine-served default when this
        call carries none; a refuse answer (ok false or accepted false)
        comes back as the res for the outstanding request id and fails the
        leg immediately instead of eating the receive deadline (the live
        engine never events a refused send)."""
        request_id = str(uuid.uuid4())
        chat_session_key = session_key or _DEFAULT_SESSION_KEY
        request_frame = {
            "type": "req",
            "id": request_id,
            "method": "chat.send",
            "params": {
                "sessionKey": chat_session_key,
                "message": message,
                "deliver": False,
                "idempotencyKey": request_id,
                "x-iam-token": _ZERO_CHECK_OPEN_API_TOKEN,
            },
        }
        await ws.send(json.dumps(request_frame))

        # A cancelled chat exits the loop with the empty sentinel: its
        # caller stopped waiting when the asyncio side was cancelled, so
        # the reply is discarded by definition, and quiet return keeps the
        # unwinding worker's bridge future free of an unretrieved
        # exception that only the dead await would have consumed.
        deadline = asyncio.get_event_loop().time() + (
            float(timeout_seconds) if timeout_seconds is not None
            else self._chat_timeout_seconds)
        recovery: tuple[str, str] | None = None
        accumulated_text = ""
        while True:
            if cancel_event is not None and cancel_event.is_set():
                return ""
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                raise TimeoutError(
                    f"[host-platform][chat] timeout waiting for final: id={request_id}"
                )
            try:
                raw = await asyncio.wait_for(
                    ws.recv(),
                    timeout=min(remaining, _RECV_SLICE_SECONDS),
                )
            except asyncio.TimeoutError:
                continue
            except Exception as e:
                if not (recovery and reconnect):
                    raise ChatUnavailableError(f"[host-platform][chat] ws closed: {e}") from e
                data = await _resume_chat(reconnect, chat_session_key, *recovery,
                                          deadline, cancel_event)
                if data is None:
                    return ""
            else:
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
            if data.get("type") == "res" and data.get("id") == request_id:
                # The res for this very chat.send: a healthy send answers
                # ok/accepted true (the ack before the events); ok false
                # or accepted false is the engine's refusal, and no
                # events follow — fail now, not at the deadline. Other res
                # frames (late answers to earlier requests, say) keep
                # being ignored.
                payload = data.get("payload")
                if (not data.get("ok", False)
                        or (isinstance(payload, dict)
                            and payload.get("accepted") is False)):
                    # Never log a recovery ticket from a rejected ACK.
                    if isinstance(payload, dict):
                        payload.pop("resumeTicket", None)
                    detail = json.dumps(data)[:300]
                    raise ChatRefusedError(
                        f"[host-platform][chat] engine refused chat.send "
                        f"for session {chat_session_key}: {detail}"
                    )
                if reconnect and isinstance(payload, dict) and payload.get("accepted") is True:
                    run_id, ticket = payload.get("runId"), payload.get("resumeTicket")
                    if isinstance(run_id, str) and run_id and isinstance(ticket, str) and ticket:
                        recovery = run_id, ticket
                continue
            if data.get("type") != "event" or data.get("event") != "chat":
                continue
            payload = data.get("payload", {})
            state = payload.get("state", "")
            if state == "final":
                for c in (payload.get("message", {}) or {}).get("content", []):
                    if c.get("type") == "text":
                        accumulated_text = c.get("text", "")
                return accumulated_text
            if state == "error":
                raise ChatRefusedError(
                    f"[host-platform][chat] agent error: "
                    f"{payload.get('errorMessage', 'unknown')}"
                )
            if state == "aborted":
                raise ChatRefusedError("[host-platform][chat] chat aborted")


async def _resume_chat(
    reconnect: Callable[[], Awaitable[Any]],
    session: str,
    run_id: str,
    ticket: str,
    deadline: float,
    cancel: threading.Event | None,
) -> dict | None:
    """Reattach without sending another prompt, bounded by the original budget."""
    from websockets.exceptions import ConnectionClosed

    async def recover() -> dict:
        delay = _RESUME_BACKOFF_SECONDS
        while True:
            try:
                ws = await reconnect()
                try:
                    return await _resume_once(ws, session, run_id, ticket)
                finally:
                    await ws.close()
            except ChatUnavailableError as exc:
                # Only a failed endpoint lookup with a transient cause can retry.
                # Definitive rejection or a missing binding must not spin.
                if not isinstance(exc.__cause__, OSError):
                    raise
                logger.warning("[agentswarm][chat] resume endpoint unavailable")
            except (OSError, ConnectionClosed) as exc:
                logger.warning("[agentswarm][chat] resume retry type=%s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(15.0, 2 * delay)

    if cancel is not None and cancel.is_set():
        return None
    logger.info("[agentswarm][chat] resuming acknowledged run")
    async with asyncio.timeout_at(deadline):
        task = asyncio.create_task(recover())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=_RECV_SLICE_SECONDS)
                if cancel is not None and cancel.is_set():
                    return None
            return task.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _resume_once(ws, session: str, run_id: str, ticket: str) -> dict:
    """Only a confirmed attachment and a matching terminal event can settle a leg."""
    request_id = str(uuid.uuid4())
    await ws.send(json.dumps({
        "type": "req", "id": request_id, "method": "chat.resume",
        "params": {"sessionKey": session, "resumeTicket": ticket},
    }))
    attached = False
    terminal = None
    # The adapter can start replay before the acknowledgement. Retain at
    # most one terminal frame, never the full stream of cumulative deltas.
    async with asyncio.timeout(30) as handshake:
        while True:
            try:
                data = json.loads(await ws.recv())
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict):
                continue
            payload = data.get("payload")
            if not isinstance(payload, dict):
                payload = {}
            if data.get("type") == "res" and data.get("id") == request_id:
                if (data.get("ok") is not True or payload.get("resumed") is not True
                        or payload.get("runId") != run_id):
                    reason = payload.get("reason")
                    if reason not in ("CACHE_LIMIT", "NO_ACTIVE_RUN", "UNAVAILABLE"):
                        reason = "unconfirmed attachment"
                    raise ChatUnavailableError(f"engine could not resume run: {reason}")
                if payload.get("state") in ("error", "aborted"):
                    raise ChatRefusedError("engine run ended with " + payload["state"])
                attached = True
                handshake.reschedule(None)
                logger.info("[agentswarm][chat] resumed acknowledged run")
            elif (data.get("type") == "event" and data.get("event") == "chat"
                  and payload.get("runId") == run_id and payload.get("sessionKey") == session
                  and payload.get("state") in ("final", "error", "aborted")):
                terminal = data
            if attached and terminal is not None:
                return terminal
