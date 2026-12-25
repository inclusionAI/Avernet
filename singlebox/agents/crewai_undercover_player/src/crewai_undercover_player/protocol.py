"""BCN V3 WebSocket protocol client, run lifecycle guard, heartbeat, and reconnect loop."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import websockets
from pydantic import BaseModel

from crewai_undercover_player.config import PlayerConfig
from crewai_undercover_player.identity import (
    BotIdentity,
    IdentityStore,
    OnboardProfile,
    default_onboard_profile,
    onboard_bot,
    set_bot_visibility,
)
from crewai_undercover_player.parser import (
    SessionMemoryStore,
    extract_message_text,
    parse_task,
)
from crewai_undercover_player.player import CrewAIUndercoverPlayer, PlayerTurnResult

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 3


class ProtocolError(Exception):
    """Base protocol exception."""


class ProtocolHandshakeError(ProtocolError):
    """Recoverable handshake error."""


class AlreadyConnectedError(ProtocolHandshakeError):
    """Server rejected bot.connect because another socket still owns this identity."""


class FatalHandshakeError(ProtocolError):
    """Non-recoverable version or capability mismatch."""


class UnsupportedProtocolVersionError(FatalHandshakeError):
    """Server did not negotiate BCN V3."""


class CapabilityMismatchError(FatalHandshakeError):
    """Server did not advertise required V3 capabilities."""


@dataclass
class ProtocolMetrics:
    """Observable counters for protocol actions and dropped stale/late emissions."""

    handshakes_ok: int = 0
    chat_send_received: int = 0
    chat_inject_received: int = 0
    chat_abort_received: int = 0
    chat_history_received: int = 0
    heartbeats_sent: int = 0
    final_events_sent: int = 0
    error_events_sent: int = 0
    dropped_aborted_events: int = 0
    dropped_late_tasks: int = 0
    dropped_stale_seq: int = 0
    dropped_stale_epoch: int = 0
    dropped_stale_inbound_seq: int = 0


@dataclass
class RunEntry:
    """Lifecycle record for a single chat.send run."""

    run_id: str
    session_key: str
    connection_epoch: int
    task: asyncio.Task[None] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    aborted: bool = False
    timed_out: bool = False
    terminal: bool = False
    last_seq: int = 0
    created_at_ms: int = field(default_factory=lambda: int(time.time() * 1000))


class AbortDecision(BaseModel):
    """Outcome of a chat.abort lookup and cancellation."""

    ok: bool
    aborted: bool = False
    aborted_run_ids: list[str] = []
    error_code: str = ""
    error_message: str = ""


class RunRegistry:
    """Tracks in-flight and terminal runs to enforce exact abort and stale/seq guards."""

    def __init__(self, metrics: ProtocolMetrics, max_retained: int = 512) -> None:
        self._metrics = metrics
        self._max_retained = max_retained
        self._runs: OrderedDict[str, RunEntry] = OrderedDict()

    def register(self, run_id: str, session_key: str, connection_epoch: int) -> RunEntry:
        entry = RunEntry(
            run_id=run_id,
            session_key=session_key,
            connection_epoch=connection_epoch,
        )
        self._runs[run_id] = entry
        self._runs.move_to_end(run_id)
        self._prune()
        return entry

    def attach_task(self, run_id: str, task: asyncio.Task[None]) -> None:
        entry = self._runs.get(run_id)
        if entry is not None:
            entry.task = task

    def get(self, run_id: str) -> RunEntry | None:
        return self._runs.get(run_id)

    def active_count(self, connection_epoch: int) -> int:
        return sum(
            1
            for entry in self._runs.values()
            if (
                entry.connection_epoch == connection_epoch
                and not entry.terminal
                and not entry.aborted
            )
        )

    def next_seq(self, run_id: str, connection_epoch: int) -> int | None:
        entry = self._runs.get(run_id)
        if entry is None:
            return None
        if entry.aborted:
            self._metrics.dropped_aborted_events += 1
            return None
        if entry.connection_epoch != connection_epoch:
            self._metrics.dropped_stale_epoch += 1
            return None
        if entry.terminal or entry.timed_out:
            self._metrics.dropped_late_tasks += 1
            return None
        return entry.last_seq + 1

    def try_commit_emit(
        self,
        run_id: str,
        connection_epoch: int,
        seq: int,
        *,
        terminal: bool,
    ) -> bool:
        """Atomically verify run state and strictly increasing seq before wire transmission."""
        entry = self._runs.get(run_id)
        if entry is None:
            self._metrics.dropped_late_tasks += 1
            return False
        if entry.aborted:
            self._metrics.dropped_aborted_events += 1
            return False
        if entry.connection_epoch != connection_epoch:
            self._metrics.dropped_stale_epoch += 1
            return False
        if entry.terminal or entry.timed_out:
            self._metrics.dropped_late_tasks += 1
            return False
        if seq <= 0 or seq <= entry.last_seq:
            self._metrics.dropped_stale_seq += 1
            return False
        entry.last_seq = seq
        if terminal:
            entry.terminal = True
        return True

    def mark_timed_out(self, run_id: str) -> None:
        entry = self._runs.get(run_id)
        if entry is not None:
            entry.timed_out = True
            entry.terminal = True
            entry.cancel_event.set()

    async def abort_run(
        self,
        session_key: str,
        run_id: str,
        *,
        cancel_wait_sec: float = 0.05,
    ) -> AbortDecision:
        """Abort an exact (session_key, run_id) run and suppress all subsequent emissions."""
        entry = self._runs.get(run_id)
        if entry is None:
            return AbortDecision(
                ok=False,
                error_code="not_found",
                error_message=f"Unknown run_id: {run_id}",
            )
        if entry.session_key != session_key:
            return AbortDecision(
                ok=False,
                error_code="invalid_request",
                error_message="run_id does not belong to the requested session_key",
            )
        if entry.terminal or entry.aborted:
            return AbortDecision(ok=True, aborted=False, aborted_run_ids=[])

        # Mark aborted & terminal BEFORE cancelling so no concurrent emission can slip through.
        entry.aborted = True
        entry.terminal = True
        entry.cancel_event.set()

        task = entry.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=cancel_wait_sec)

        return AbortDecision(ok=True, aborted=True, aborted_run_ids=[run_id])

    async def cancel_epoch(self, connection_epoch: int) -> None:
        """Cancel and invalidate all active runs tied to a closed WebSocket epoch."""
        tasks: list[asyncio.Task[None]] = []
        for entry in self._runs.values():
            if entry.connection_epoch == connection_epoch and not entry.terminal:
                entry.terminal = True
                entry.cancel_event.set()
                if entry.task is not None and not entry.task.done():
                    entry.task.cancel()
                    tasks.append(entry.task)
        if tasks:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=1.0,
                )

    def _prune(self) -> None:
        while len(self._runs) > self._max_retained:
            oldest_key = next(iter(self._runs))
            oldest = self._runs[oldest_key]
            if not oldest.terminal:
                break
            self._runs.popitem(last=False)


class SessionHistoryStore:
    """Per-session local chat history strictly scoped for chat.history responses only."""

    def __init__(self, max_sessions: int = 128, max_messages_per_session: int = 200) -> None:
        self._max_sessions = max_sessions
        self._max_messages = max_messages_per_session
        self._history: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    def append(self, session_key: str, role: str, content: str, timestamp_ms: int) -> None:
        bucket = self._history.setdefault(session_key, [])
        bucket.append({"role": role, "content": content, "timestamp": timestamp_ms})
        if len(bucket) > self._max_messages:
            del bucket[: len(bucket) - self._max_messages]
        self._history.move_to_end(session_key)
        while len(self._history) > self._max_sessions:
            self._history.popitem(last=False)

    def query(self, session_key: str, limit: int | None = None) -> list[dict[str, Any]]:
        messages = list(self._history.get(session_key, []))
        if limit is not None and limit >= 0:
            return messages[-limit:] if limit > 0 else []
        return messages


def _is_loopback_ws(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _swallow_done_exception(task: asyncio.Task[Any]) -> None:
    if task.cancelled():
        return
    with contextlib.suppress(Exception):
        task.exception()


def _now_ms() -> int:
    return int(time.time() * 1000)


class BcnV3Client:
    """Async BCN V3 WebSocket client connecting CrewAIUndercoverPlayer to Avernet BCS."""

    def __init__(
        self,
        config: PlayerConfig,
        player: CrewAIUndercoverPlayer,
        *,
        identity_store: IdentityStore | None = None,
        memory_store: SessionMemoryStore | None = None,
        onboard_fn: Callable[[str, str, OnboardProfile], Awaitable[dict[str, Any]]] | None = None,
        visibility_fn: Callable[[str, str, str, str], Awaitable[dict[str, Any]]] | None = None,
        on_turn_result: Callable[[PlayerTurnResult], None] | None = None,
        env_sink: MutableMapping[str, str] | None = None,
    ) -> None:
        self.config = config
        self.player = player
        self.identity_store = identity_store or IdentityStore(config.state_file)
        self.memory_store = memory_store or SessionMemoryStore()
        self.onboard_fn = onboard_fn or self._default_onboard
        self.visibility_fn = visibility_fn or self._default_set_visibility
        self.on_turn_result = on_turn_result
        self.env_sink: MutableMapping[str, str] = os.environ if env_sink is None else env_sink

        self.metrics = ProtocolMetrics()
        self.runs = RunRegistry(self.metrics)
        self.history = SessionHistoryStore()

        self._identity: BotIdentity | None = self.identity_store.load(
            expected_ws_url=config.bcs_ws_url
        )
        self._connection_epoch = 0
        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._inbound_seq_by_session: dict[str, int] = {}
        self._ready_event = asyncio.Event()

    @property
    def identity(self) -> BotIdentity | None:
        return self._identity

    async def _default_onboard(
        self,
        api_url: str,
        token: str,
        profile: OnboardProfile,
    ) -> dict[str, Any]:
        return await onboard_bot(api_url, token, profile)

    async def _default_set_visibility(
        self,
        api_url: str,
        bot_uuid: str,
        token: str,
        visibility: str,
    ) -> dict[str, Any]:
        return await set_bot_visibility(api_url, bot_uuid, token, visibility)

    async def _send_json(self, ws: Any, frame: dict[str, Any]) -> None:
        raw = json.dumps(frame, ensure_ascii=False)
        async with self._send_lock:
            await ws.send(raw)

    async def _send_ok(self, ws: Any, req_id: str, payload: dict[str, Any]) -> None:
        await self._send_json(ws, {"type": "res", "id": req_id, "ok": True, "payload": payload})

    async def _send_error(
        self,
        ws: Any,
        req_id: str,
        code: str,
        message: str,
        *,
        retryable: bool = False,
    ) -> None:
        await self._send_json(
            ws,
            {
                "type": "res",
                "id": req_id,
                "ok": False,
                "error": {
                    "code": code,
                    "message": message,
                    "retryable": retryable,
                    "retry_after_ms": None,
                },
            },
        )

    async def emit_chat_event(
        self,
        *,
        ws: Any,
        connection_epoch: int,
        run_id: str,
        session_id: str,
        seq: int,
        state: str,
        content: str = "",
        stop_reason: str = "",
        error_code: str = "",
        error_message: str = "",
    ) -> bool:
        """Emit a canonical V3 chat Run Event only if run state, epoch, and seq are valid."""
        is_terminal = state in {"final", "error", "aborted"}
        async with self._send_lock:
            if not self.runs.try_commit_emit(
                run_id,
                connection_epoch,
                seq,
                terminal=is_terminal,
            ):
                logger.info(
                    "Dropped stale/aborted event run_id=%s seq=%s state=%s epoch=%s",
                    run_id,
                    seq,
                    state,
                    connection_epoch,
                )
                return False

            payload: dict[str, Any] = {
                "runId": run_id,
                "sessionId": session_id,
                "seq": seq,
                "ts": _now_ms(),
                "state": state,
            }
            if state in {"delta", "final"}:
                payload["content"] = content
            if stop_reason:
                payload["stopReason"] = stop_reason
            if state == "error":
                payload["errorCode"] = error_code or "ENGINE_ERROR"
                payload["errorMessage"] = error_message or "Execution failed"

            frame = {
                "type": "event",
                "event": "chat",
                "payload": payload,
                "seq": seq,
            }
            await ws.send(json.dumps(frame, ensure_ascii=False))

        if state == "final":
            self.metrics.final_events_sent += 1
        elif state == "error":
            self.metrics.error_events_sent += 1
        return True

    async def _perform_handshake(self, ws: Any) -> BotIdentity:
        req_id = f"connect-{uuid4().hex[:12]}"
        params: dict[str, Any] = {
            "protocol_version": PROTOCOL_VERSION,
            "client_kind": self.config.client_kind,
        }
        if self._identity is not None and self._identity.token:
            params["token"] = self._identity.token

        await self._send_json(
            ws,
            {
                "type": "req",
                "id": req_id,
                "method": "bot.connect",
                "params": params,
            },
        )

        raw_res = await asyncio.wait_for(ws.recv(), timeout=15.0)
        if not isinstance(raw_res, str):
            raise ProtocolHandshakeError("Expected JSON text frame for bot.connect response")
        frame = json.loads(raw_res)
        if frame.get("type") != "res" or frame.get("id") != req_id:
            raise ProtocolHandshakeError(f"Unexpected handshake response frame: {frame}")

        if not frame.get("ok"):
            err = frame.get("error") or {}
            code = str(err.get("code") or "handshake_failed")
            msg = str(err.get("message") or "bot.connect rejected")
            if code == "already_connected":
                raise AlreadyConnectedError(f"already_connected: {msg}")
            if code == "unsupported_protocol_version":
                raise UnsupportedProtocolVersionError(f"{code}: {msg}")
            raise ProtocolHandshakeError(f"{code}: {msg}")

        payload = frame.get("payload") or {}
        negotiated_version = payload.get("protocol_version")
        if negotiated_version != PROTOCOL_VERSION:
            raise UnsupportedProtocolVersionError(
                f"Expected protocol_version={PROTOCOL_VERSION}, got {negotiated_version!r}"
            )

        capabilities = payload.get("capabilities") or {}
        if capabilities.get("unified_run_events") is not True:
            raise CapabilityMismatchError(
                "BCN V3 handshake missing capabilities.unified_run_events=true"
            )
        if capabilities.get("canonical_session_id") is not True:
            raise CapabilityMismatchError(
                "BCN V3 handshake missing capabilities.canonical_session_id=true"
            )

        deprecation = payload.get("deprecation")
        if deprecation:
            logger.warning("BCN protocol deprecation notice: %s", deprecation)

        token = str(payload.get("token") or "").strip()
        bot_uuid = str(payload.get("bot_uuid") or "").strip()
        if not token or not bot_uuid:
            raise ProtocolHandshakeError("bot.connect response missing token or bot_uuid")

        env_map = payload.get("env")
        if isinstance(env_map, dict):
            for key, value in env_map.items():
                if isinstance(key, str) and isinstance(value, str):
                    self.env_sink[key] = value

        is_new = bool(payload.get("is_new", False))
        previously_onboarded = (
            self._identity is not None
            and self._identity.bot_uuid == bot_uuid
            and self._identity.onboarded
            and not is_new
        )
        identity = BotIdentity(
            bot_uuid=bot_uuid,
            token=token,
            name=self.config.player_name,
            bcs_ws_url=self.config.bcs_ws_url,
            onboarded=previously_onboarded,
        )
        self._identity = identity
        self.identity_store.save(identity)
        self.metrics.handshakes_ok += 1

        if self.config.auto_onboard and (is_new or not identity.onboarded):
            profile = default_onboard_profile(self.config.player_name, self.config.player_persona)
            await self.onboard_fn(self.config.bcs_api_url, token, profile)
            if self.config.auto_public_visibility:
                await self.visibility_fn(self.config.bcs_api_url, bot_uuid, token, "public")
            identity.onboarded = True
            self.identity_store.save(identity)
            logger.info(
                "Onboarded CrewAI player name=%s bot_uuid=%s visibility=%s",
                self.config.player_name,
                bot_uuid,
                "public" if self.config.auto_public_visibility else "default",
            )

        return identity

    async def _heartbeat_loop(self, ws: Any, connection_epoch: int) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_interval_sec)
            if connection_epoch != self._connection_epoch:
                return
            status = "busy" if self.runs.active_count(connection_epoch) > 0 else "idle"
            req_id = f"status-{uuid4().hex[:10]}"
            await self._send_json(
                ws,
                {
                    "type": "req",
                    "id": req_id,
                    "method": "bot.status",
                    "params": {"status": status},
                },
            )
            self.metrics.heartbeats_sent += 1

    def _validate_v3_session_params(self, params: dict[str, Any]) -> tuple[str, str | None]:
        bcs_session_id = params.get("bcs_session_id")
        session_key = params.get("session_key")
        if not isinstance(bcs_session_id, str) or not bcs_session_id.strip():
            return "", "V3 requests require a non-empty bcs_session_id"
        if not isinstance(session_key, str) or session_key.strip() != bcs_session_id.strip():
            return "", "V3 session_key must exactly equal bcs_session_id"
        return bcs_session_id.strip(), None

    async def _execute_chat_send(
        self,
        *,
        ws: Any,
        connection_epoch: int,
        run_id: str,
        session_id: str,
        raw_text: str,
        timeout_ms: int | None,
    ) -> None:
        timeout_sec = (timeout_ms / 1000.0) if timeout_ms and timeout_ms > 0 else None
        entry = self.runs.get(run_id)
        cancel_event = entry.cancel_event if entry is not None else None
        try:
            task_obj = parse_task(session_id, raw_text, self.memory_store)
            inner_task = asyncio.create_task(
                self.player.handle_task(task_obj, cancel_event=cancel_event),
                name=f"crewai-exec-{run_id}",
            )
            if timeout_sec is not None:
                done, _ = await asyncio.wait({inner_task}, timeout=timeout_sec)
                if not done:
                    self.runs.mark_timed_out(run_id)
                    inner_task.add_done_callback(_swallow_done_exception)
                    inner_task.cancel()
                    self.metrics.dropped_late_tasks += 1
                    logger.warning(
                        "Run %s timed out after %sms; dropping late output",
                        run_id,
                        timeout_ms,
                    )
                    return
                turn_result = inner_task.result()
            else:
                turn_result = await inner_task

            if self.on_turn_result is not None:
                self.on_turn_result(turn_result)

            seq = self.runs.next_seq(run_id, connection_epoch)
            if seq is None:
                return

            sent = await self.emit_chat_event(
                ws=ws,
                connection_epoch=connection_epoch,
                run_id=run_id,
                session_id=session_id,
                seq=seq,
                state="final",
                content=turn_result.text,
                stop_reason="complete",
            )
            if sent:
                self.history.append(session_id, "assistant", turn_result.text, _now_ms())
        except asyncio.CancelledError:
            logger.info("Run %s cancelled cleanly; suppressing any further output", run_id)
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("Run %s failed unexpectedly: %s", run_id, exc)
            seq = self.runs.next_seq(run_id, connection_epoch)
            if seq is not None:
                with contextlib.suppress(Exception):
                    await self.emit_chat_event(
                        ws=ws,
                        connection_epoch=connection_epoch,
                        run_id=run_id,
                        session_id=session_id,
                        seq=seq,
                        state="error",
                        error_code="ENGINE_ERROR",
                        error_message=str(exc),
                    )

    async def _handle_request(self, ws: Any, connection_epoch: int, frame: dict[str, Any]) -> None:
        req_id = str(frame.get("id") or "")
        method = str(frame.get("method") or "")
        params = frame.get("params")
        if not isinstance(params, dict):
            params = {}

        if method == "chat.send":
            self.metrics.chat_send_received += 1
            session_id, err = self._validate_v3_session_params(params)
            if err is not None:
                await self._send_error(ws, req_id, "invalid_request", err)
                return

            inbound_seq = params.get("seq")
            if isinstance(inbound_seq, int) and not isinstance(inbound_seq, bool):
                prev_seq = self._inbound_seq_by_session.get(session_id)
                if prev_seq is not None and inbound_seq <= prev_seq:
                    self.metrics.dropped_stale_inbound_seq += 1
                    await self._send_error(
                        ws,
                        req_id,
                        "invalid_request",
                        f"Stale inbound seq {inbound_seq} <= {prev_seq}",
                    )
                    return
                self._inbound_seq_by_session[session_id] = inbound_seq

            raw_text = extract_message_text(params.get("message", ""))
            msg_ts = _now_ms()
            if isinstance(params.get("message"), dict) and isinstance(
                params["message"].get("timestamp"), int
            ):
                msg_ts = int(params["message"]["timestamp"])
            self.history.append(session_id, "user", raw_text, msg_ts)

            # Echo BCS's unique delivery request id (e.g. smnode-...) as run_id so V3
            # state-machine events and exact-run chat.abort match BCS bot_run_context.
            run_id = req_id.strip() or f"run-{uuid4().hex}"
            existing = self.runs.get(run_id)
            if existing is not None:
                if existing.session_key != session_id:
                    await self._send_error(
                        ws,
                        req_id,
                        "invalid_request",
                        "Delivery request id reused across different sessions",
                    )
                    return
                await self._send_ok(ws, req_id, {"run_id": run_id})
                return

            self.runs.register(run_id, session_id, connection_epoch)
            await self._send_ok(ws, req_id, {"run_id": run_id})

            timeout_ms = params.get("timeout_ms")
            parsed_timeout = int(timeout_ms) if isinstance(timeout_ms, int) else None
            task = asyncio.create_task(
                self._execute_chat_send(
                    ws=ws,
                    connection_epoch=connection_epoch,
                    run_id=run_id,
                    session_id=session_id,
                    raw_text=raw_text,
                    timeout_ms=parsed_timeout,
                ),
                name=f"bcn-run-{run_id}",
            )
            self.runs.attach_task(run_id, task)
            return

        if method == "chat.inject":
            self.metrics.chat_inject_received += 1
            session_id, err = self._validate_v3_session_params(params)
            if err is not None:
                await self._send_error(ws, req_id, "invalid_request", err)
                return
            raw_text = extract_message_text(params.get("message", ""))
            # Record for chat.history queries only; never injected into CrewAI game context.
            self.history.append(session_id, "user", raw_text, _now_ms())
            await self._send_ok(ws, req_id, {})
            return

        if method == "chat.abort":
            self.metrics.chat_abort_received += 1
            session_key = params.get("session_key")
            run_id = params.get("run_id")
            if not isinstance(session_key, str) or not session_key.strip():
                await self._send_error(
                    ws, req_id, "invalid_request", "chat.abort requires session_key"
                )
                return
            if not isinstance(run_id, str) or not run_id.strip():
                await self._send_error(
                    ws, req_id, "invalid_request", "chat.abort requires exact run_id"
                )
                return

            decision = await self.runs.abort_run(session_key.strip(), run_id.strip())
            if not decision.ok:
                await self._send_error(ws, req_id, decision.error_code, decision.error_message)
                return
            await self._send_ok(
                ws,
                req_id,
                {
                    "aborted": decision.aborted,
                    "aborted_run_ids": decision.aborted_run_ids,
                },
            )
            return

        if method == "chat.history":
            self.metrics.chat_history_received += 1
            session_key = params.get("session_key")
            if not isinstance(session_key, str) or not session_key.strip():
                await self._send_error(
                    ws, req_id, "invalid_request", "chat.history requires session_key"
                )
                return
            limit = params.get("limit")
            parsed_limit = int(limit) if isinstance(limit, int) else None
            messages = self.history.query(session_key.strip(), limit=parsed_limit)
            await self._send_ok(
                ws,
                req_id,
                {
                    "session_key": session_key.strip(),
                    "session_id": session_key.strip(),
                    "messages": messages,
                },
            )
            return

        await self._send_error(ws, req_id, "unknown_method", f"Unknown method: {method}")

    async def run_once(self, stop_event: asyncio.Event | None = None) -> None:
        """Connect once, perform BCN V3 handshake, and process frames until closed or stopped."""
        self._connection_epoch += 1
        epoch = self._connection_epoch

        connect_kwargs: dict[str, Any] = {}
        if _is_loopback_ws(self.config.bcs_ws_url):
            connect_kwargs["proxy"] = None

        async with websockets.connect(self.config.bcs_ws_url, **connect_kwargs) as ws:
            self._ws = ws
            identity = await self._perform_handshake(ws)
            self._ready_event.set()
            logger.info(
                "CrewAI player connected; engine ready (name=%s bot_uuid=%s v3)",
                identity.name,
                identity.bot_uuid,
            )

            heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(ws, epoch),
                name=f"bcn-heartbeat-{epoch}",
            )
            stop_waiter: asyncio.Task[bool] | None = None
            if stop_event is not None:
                stop_waiter = asyncio.create_task(stop_event.wait(), name=f"bcn-stop-{epoch}")

            try:
                while True:
                    recv_task = asyncio.create_task(ws.recv())
                    wait_set: set[asyncio.Task[Any]] = {recv_task}
                    if stop_waiter is not None:
                        wait_set.add(stop_waiter)

                    done, _ = await asyncio.wait(wait_set, return_when=asyncio.FIRST_COMPLETED)
                    if stop_waiter is not None and stop_waiter in done:
                        recv_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, Exception):
                            await recv_task
                        await ws.close()
                        return

                    try:
                        raw_msg = recv_task.result()
                    except websockets.ConnectionClosed:
                        return

                    if not isinstance(raw_msg, str):
                        continue
                    try:
                        frame = json.loads(raw_msg)
                    except ValueError:
                        logger.warning("Ignoring malformed JSON frame")
                        continue

                    frame_type = frame.get("type")
                    if frame_type == "req":
                        await self._handle_request(ws, epoch, frame)
                    elif frame_type == "event" and frame.get("event") == "bot.kicked":
                        logger.warning("Received bot.kicked event: %s", frame.get("payload"))
                        return
            finally:
                heartbeat_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat_task
                if stop_waiter is not None and not stop_waiter.done():
                    stop_waiter.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await stop_waiter
                await self.runs.cancel_epoch(epoch)
                self._ws = None

    async def run_forever(self, stop_event: asyncio.Event | None = None) -> None:
        """Run with exponential backoff reconnection (1s -> 30s), preserving bot token."""
        backoff = self.config.reconnect_initial_sec
        while stop_event is None or not stop_event.is_set():
            started_at = time.monotonic()
            try:
                await self.run_once(stop_event=stop_event)
                if stop_event is not None and stop_event.is_set():
                    return
                if time.monotonic() - started_at > 5.0:
                    backoff = self.config.reconnect_initial_sec
                logger.warning("WebSocket disconnected; reconnecting in %.1fs", backoff)
            except FatalHandshakeError:
                logger.error("Fatal BCN V3 handshake error; stopping without retry")
                raise
            except AlreadyConnectedError as exc:
                logger.warning(
                    "Server reported already_connected (%s); keeping token and retrying in %.1fs",
                    exc,
                    backoff,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("Connection error (%s); reconnecting in %.1fs", exc, backoff)

            if stop_event is not None:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=backoff)
                    return
                except TimeoutError:
                    pass
            else:
                await asyncio.sleep(backoff)
            backoff = min(self.config.reconnect_max_sec, backoff * 2.0)
