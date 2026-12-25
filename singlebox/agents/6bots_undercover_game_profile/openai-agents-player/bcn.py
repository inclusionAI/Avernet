"""Bot WebSocket V3, with one terminal event per accepted run."""

import asyncio
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from hashlib import sha256
import json
import logging
import time
from typing import Protocol
from uuid import uuid4

from ballot import DECISIONS
from evidence.check_exclusive import valid_session
from player import GameTask, InvalidOutput, InvalidTask, parse_task, reserve_vote

LOG = logging.getLogger(__name__)


class Connection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...


Decision = Callable[[GameTask, str, Callable[..., None]], Awaitable[str]]


class HandshakeError(RuntimeError):
    pass


def audit(event: str, **fields) -> None:
    LOG.info("%s", json.dumps({"event": event, "ts": int(time.time() * 1000), **fields}, ensure_ascii=False))


def request(method: str, params: dict, request_id: str) -> dict:
    return {"type": "req", "id": request_id, "method": method, "params": params}


def session_key(params: dict) -> str:
    canonical = params.get("bcs_session_id")
    if not isinstance(canonical, str) or not canonical.strip() or params.get("session_key") != canonical:
        raise InvalidTask("canonical_session_required")
    context = params.get("session_context")
    if isinstance(context, dict) and context.get("session_id", canonical) != canonical:
        raise InvalidTask("session_group_mismatch")
    group = params.get("bcs_group_id")
    if group is None:
        return canonical
    parent, _, suffix = canonical.rpartition(":")
    # BCS task.dispatch puts the session in both fields and the group in channel.thread_id.
    if group == canonical:
        channel = params.get("channel")
        if (not isinstance(context, dict) or context.get("session_id") != canonical
                or not isinstance(channel, dict) or not suffix):
            raise InvalidTask("session_group_mismatch")
        group = channel.get("thread_id")
    if not parent.strip() or group != parent:
        raise InvalidTask("session_group_mismatch")
    return canonical


def task_text(params: dict) -> str:
    context = params.get("session_context")
    original = context.get("message") if isinstance(context, dict) else None
    if isinstance(original, str) and original.strip():
        return original

    message = params.get("message")
    blocks = message.get("content") if isinstance(message, dict) else None
    if not isinstance(blocks, list):
        raise InvalidTask("missing_message")
    return "\n".join(
        item["text"] for item in blocks
        if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
    )


@dataclass
class Run:
    id: str
    session: str
    game_task: GameTask
    timeout: float
    started: float
    digest: bytes
    accepted: bool
    job: asyncio.Task | None = None
    outcome: str | None = None

    @property
    def node(self) -> str:
        return self.game_task.node


@dataclass(frozen=True)
class Interrupted:
    """Keep the original budget and binding without saving words or model drafts."""
    id: str
    session: str
    node: str
    started: float
    deadline: float
    digest: bytes
    accepted: bool
    cancelled: bool = False


# A session string seals a run once a terminal write has started. Only an
# unwritten run can resume. A queued cancellation can only emit "aborted".
RunHistory = OrderedDict[str, str | Interrupted]


class BotConnection:
    def __init__(
        self, socket: Connection, bot_id: str, decide: Decision, history: RunHistory,
        *, scope: str | None = None, verify: Callable[[], str] | None = None,
    ) -> None:
        self.scope, self.verify = scope, verify
        self.socket = socket
        self.bot_id = bot_id
        self.decide = decide
        self.pending: dict[str, Run] = {}
        self.history = history
        self.writers: set[asyncio.Task] = set()
        self.sending = asyncio.Lock()
        self.connection_lost = asyncio.Event()

    async def send(self, frame: dict) -> None:
        async with self.sending:
            await self._send_locked(frame)

    async def _send_locked(self, frame: dict) -> None:
        if self.connection_lost.is_set():
            raise ConnectionError("BCN connection lost")
        try:
            await self.socket.send(json.dumps(frame, ensure_ascii=False))
        except Exception:
            # A failed writer may release the lock before recv notices the loss.
            self.connection_lost.set()
            raise

    async def handshake(self, token: str) -> None:
        request_id = str(uuid4())
        await self.send(request("bot.connect", {
            "protocol_version": 3, "client_kind": "custom-engine", "token": token,
        }, request_id))
        frame = json.loads(await asyncio.wait_for(self.socket.recv(), timeout=20))
        if not isinstance(frame, dict) or frame.get("type") != "res" or frame.get("id") != request_id:
            raise HandshakeError("invalid bot.connect response")
        if frame.get("ok") is not True:
            raise HandshakeError("already_connected" if (frame.get("error") or {}).get("code") == "already_connected"
                                 else "bot.connect rejected")
        payload = frame.get("payload") or {}
        if payload.get("is_new") or payload.get("bot_uuid") != self.bot_id:
            raise HandshakeError("BCN token did not restore the selected Bot identity")
        capabilities = payload.get("capabilities") or {}
        if (
            payload.get("protocol_version") != 3
            or capabilities.get("unified_run_events") is not True
            or capabilities.get("canonical_session_id") is not True
        ):
            raise HandshakeError("BCN did not negotiate the required V3 capabilities")
        audit("connected", protocol_version=3, bot_id=self.bot_id)

    async def heartbeat(self) -> None:
        while True:
            await asyncio.sleep(60)
            if self.verify:
                await asyncio.to_thread(self.verify)
            await self.send(request("bot.status", {}, str(uuid4())))

    async def response(self, request_id: str, payload: dict) -> None:
        await self.send({"type": "res", "id": request_id, "ok": True, "payload": payload})

    async def error(self, request_id: str, code: str, message: str) -> None:
        await self.send({
            "type": "res", "id": request_id, "ok": False,
            "error": {"code": code, "message": message, "retryable": False},
        })

    async def handle(self, frame: dict) -> None:
        if not isinstance(frame, dict) or frame.get("type") != "req" or not isinstance(frame.get("id"), str):
            return
        request_id = frame["id"]
        method = frame.get("method")
        params = frame.get("params")
        if not isinstance(params, dict):
            await self.error(request_id, "INVALID_REQUEST", "request params must be an object")
            return
        if self.scope and method in ("chat.send", "chat.inject", "chat.abort", "chat.history"):
            key = params.get("session_key")
            allowed = key == self.scope if ":" in self.scope else valid_session(key, self.scope)
            if not allowed:
                await self.error(request_id, "SCOPE_MISMATCH", "outside the verified table or exercise")
                return
        try:
            if method == "chat.send":
                await self.start(request_id, params)
            elif method == "chat.abort":
                await self.abort(request_id, params)
            elif method == "chat.inject":
                session_key(params)
                await self.response(request_id, {})
            elif method == "chat.history":
                key = params.get("session_key")
                if not isinstance(key, str) or not key:
                    raise InvalidTask("missing_session_key")
                await self.response(request_id, {"session_key": key, "messages": [], "has_more": False})
            else:
                await self.error(request_id, "METHOD_NOT_SUPPORTED", "method is not supported")
        except InvalidTask as error:
            audit("task_rejected", reason=str(error))
            await self.error(request_id, "INVALID_REQUEST", str(error))

    async def start(self, request_id: str, params: dict) -> None:
        session = session_key(params)
        context = params.get("session_context")
        recipient = context.get("recipient") if isinstance(context, dict) else None
        if recipient is not None and recipient != self.bot_id:
            await self.error(request_id, "SCOPE_MISMATCH", "message belongs to another Bot")
            return

        run_id = params.get("idempotency_key") or request_id
        if not isinstance(run_id, str) or not run_id.strip():
            raise InvalidTask("invalid_run_id")
        prior = self.pending.get(run_id)
        previous = self.history.get(run_id)
        lost = previous if isinstance(previous, Interrupted) else None
        known = prior or lost
        owner = known.session if known else previous
        if owner is not None and owner != session:
            await self.error(request_id, "SCOPE_MISMATCH", "run belongs to another session")
            return
        if prior or isinstance(previous, str):
            await self.response(request_id, {"run_id": run_id})
            return

        timeout_ms = params.get("timeout_ms")
        if timeout_ms is None:
            timeout_ms = 180_000
        if type(timeout_ms) is not int or timeout_ms <= 0:
            raise InvalidTask("invalid_timeout")
        started = time.monotonic()
        if lost and started >= lost.deadline:
            # Keep the deadline: a second retry must not turn TIMEOUT into an ACK.
            await self.error(request_id, "TIMEOUT", "original run expired during disconnect")
            return
        message = params.get("message")
        if isinstance(message, dict) and "timestamp" in message:
            sent_ms = message["timestamp"]
            if type(sent_ms) is not int or sent_ms < 0:
                raise InvalidTask("invalid_message_timestamp")
            # BCS task.dispatch emits Unix seconds, state-machine nodes emit milliseconds.
            if sent_ms < 100_000_000_000:
                sent_ms *= 1000
            # Convert BCS wall time to the remaining monotonic budget once, on receipt.
            timeout_ms -= max(0, time.time_ns() // 1_000_000 - sent_ms)
            if timeout_ms <= 0:
                audit("task_rejected", reason="deadline_elapsed", session_id=session, run_id=run_id)
                await self.error(request_id, "TIMEOUT", "task expired before acceptance")
                return
        text = task_text(params)
        digest = sha256(text.encode("utf-8", "surrogatepass")).digest()
        timeout = timeout_ms / 1000
        if lost:
            if digest != lost.digest:
                raise InvalidTask("redelivery_task_mismatch")
            if lost.cancelled:
                await self.response(request_id, {"run_id": run_id})
                await self._write_abort(lost)
                return
            timeout = min(timeout, lost.deadline - started)
        game_task = replace(parse_task(text), deadline=started + timeout)
        run = Run(run_id, session, game_task, timeout, started, digest, bool(lost and lost.accepted))
        self.history.pop(run_id, None)
        self.pending[run_id] = run
        await self.response(request_id, {"run_id": run_id})
        audit("resumed" if run.accepted else "accepted", run_id=run_id, session_id=session, node=run.node)
        run.accepted = True
        run.job = asyncio.create_task(self.respond(run))
        self.writers.add(run.job)
        run.job.add_done_callback(self.writers.discard)
        run.job.add_done_callback(self.consume_job)

    def _remember(self, run_id: str, record: str | Interrupted) -> None:
        self.history[run_id] = record
        self.history.move_to_end(run_id)
        if len(self.history) > 1024:
            self.history.popitem(last=False)

    def claim(self, run: Run, outcome: str) -> bool:
        # No suspension here. Abort and model completion cannot both claim the run.
        if self.pending.get(run.id) is not run:
            return False
        del self.pending[run.id]
        run.outcome = outcome
        if outcome in {"disconnected", "aborted"}:
            self._remember(run.id, Interrupted(run.id, run.session, run.node, run.started,
                                               run.started + run.timeout, run.digest, run.accepted,
                                               cancelled=outcome == "aborted"))
            if outcome == "disconnected":
                audit("interrupted", session_id=run.session, run_id=run.id, node=run.node)
        else:
            self._remember(run.id, run.session)
        return True

    async def _run_event_locked(self, run: Run | Interrupted, state: str, *, decision: dict | None = None, **fields) -> None:
        try:
            await self._send_locked({
                "type": "event", "event": "chat", "seq": 1,
                "payload": {
                    "runId": run.id, "sessionId": run.session, "seq": 1,
                    "ts": int(time.time() * 1000), "state": state, **fields,
                },
            })
        except (Exception, asyncio.CancelledError):
            # The peer may already have received the frame. Never replay this write.
            audit("delivery_unknown", session_id=run.session, run_id=run.id, node=run.node, state=state)
            raise
        if decision is not None:
            audit(**decision, session_id=run.session, run_id=run.id, node=run.node)
        audit(state, session_id=run.session, run_id=run.id, node=run.node,
              elapsed_ms=int((time.monotonic() - run.started) * 1000),
              **({"error_code": fields["errorCode"]} if "errorCode" in fields else {}))

    async def abort(self, request_id: str, params: dict) -> None:
        run_id, session = params.get("run_id"), params.get("session_key")
        if not all(isinstance(value, str) and value.strip() for value in (run_id, session)):
            raise InvalidTask("abort_requires_run_and_session")
        previous = self.history.get(run_id)
        run = self.pending.get(run_id) or (previous if isinstance(previous, Interrupted) else None)
        known_session = run.session if run else previous
        if known_session is None:
            await self.error(request_id, "RUN_NOT_FOUND", "run is unknown")
        elif known_session != session:
            await self.error(request_id, "SCOPE_MISMATCH", "run belongs to another session")
        elif run is None or (isinstance(run, Interrupted) and time.monotonic() >= run.deadline):
            await self.response(request_id, {"aborted": False, "aborted_run_ids": []})
        else:
            if isinstance(run, Interrupted):
                self._remember(run.id, replace(run, cancelled=True))
            else:
                self.claim(run, "aborted")
                if run.job is not None:
                    run.job.cancel()
            await self._write_abort(run)
            await self.response(request_id, {"aborted": True, "aborted_run_ids": [run_id]})

    async def _write_abort(self, run: Run | Interrupted) -> None:
        # Suppress the model immediately, but seal delivery only at the send
        # boundary. A dead socket or cancellation while queued never wrote it.
        async with self.sending:
            if self.connection_lost.is_set():
                raise ConnectionError("BCN connection lost before cancellation")
            self._remember(run.id, run.session)
            await self._run_event_locked(run, "aborted", stopReason="aborted")

    async def respond(self, run: Run) -> None:
        decision = None

        def remember(event: str, **fields) -> None:
            nonlocal decision
            decision = {"event": event, **fields}

        def run_audit(event: str, **fields) -> None:
            audit(event, session_id=run.session, run_id=run.id, node=run.node, **fields)

        def model_audit(event: str, **fields) -> None:
            if run.outcome is not None:
                return
            # Only the ballot actually written to the socket belongs in the delivery log.
            if event in DECISIONS:
                remember(event, **fields)
            else:
                run_audit(event, **fields)

        def consume_result(task: asyncio.Task) -> None:
            if not task.cancelled():
                task.exception()
                if run.outcome in {"aborted", "timeout", "disconnected", "fallback_at_deadline"}:
                    run_audit("late_result_discarded")

        worker = None
        try:
            deadline = run.started + run.timeout
            backup = reserve_vote(run.game_task, run.session)
            # Reserve delivery time only when the player has a legal fallback.
            reserve = min(1.0, run.timeout / 5) if backup is not None else 0.0
            model_budget = deadline - time.monotonic() - reserve
            if model_budget > 0:
                worker = asyncio.create_task(self.decide(run.game_task, run.session, model_audit))
                worker.add_done_callback(consume_result)
                await asyncio.wait({worker}, timeout=model_budget)
            unanswered = worker is None or not worker.done()
            # The model can finish on time but wait behind another frame. Keep the run
            # abortable until we can check its deadline and start writing without yielding.
            async with self.sending:
                if self.connection_lost.is_set():
                    self.claim(run, "disconnected")
                    return
                if time.monotonic() >= deadline or (unanswered and backup is None):
                    if self.claim(run, "timeout"):
                        await self._run_event_locked(run, "error", errorCode="TIMEOUT",
                                                     errorMessage="player run timed out")
                    return
                if unanswered:
                    reply = backup.submit(remember, "model_deadline")
                else:
                    try:
                        reply = worker.result()
                    except (Exception, asyncio.CancelledError) as error:
                        code = "INVALID_OUTPUT" if isinstance(error, InvalidOutput) else "MODEL_ERROR"
                        if self.claim(run, "error"):
                            run_audit("decision_failed", error_type=type(error).__name__)
                            await self._run_event_locked(run, "error", errorCode=code,
                                                         errorMessage="player could not decide")
                        return
                if self.claim(run, "fallback_at_deadline" if unanswered else "final"):
                    await self._run_event_locked(run, "final", decision=decision, content=reply, stopReason="complete")
        finally:
            if worker is not None and not worker.done():
                worker.cancel()

    @staticmethod
    def consume_job(task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            audit("run_delivery_failed", error_type=type(error).__name__)

    async def receive(self) -> None:
        try:
            while not self.connection_lost.is_set():
                message = await self.socket.recv()
                try:
                    frame = json.loads(message)
                except (ValueError, UnicodeError):
                    audit("invalid_json_frame")
                    continue
                await self.handle(frame)
        finally:
            # A ready model can enter the send lock before serve() wakes up.
            self.connection_lost.set()

    async def serve(self, token: str) -> None:
        await self.handshake(token)
        if self.verify:
            await asyncio.to_thread(self.verify)
        receiver = asyncio.create_task(self.receive())
        heartbeat = asyncio.create_task(self.heartbeat())
        failed = asyncio.create_task(self.connection_lost.wait())
        try:
            done, _ = await asyncio.wait((receiver, heartbeat, failed), return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
            raise ConnectionError("BCN connection lost")
        finally:
            for run in list(self.pending.values()):
                self.claim(run, "disconnected")
            # A blocked terminal send has already left pending.
            jobs = [receiver, heartbeat, failed, *self.writers]
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
