"""Per-socket BCN V3 lifecycle. One writer wins the race to each terminal."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .domain import Card, Player, Task
from .tasks import message_text, parse_task

Send = Callable[[dict], Awaitable[None]]
log = logging.getLogger(__name__)


@dataclass
class Session:
    key: str
    position: tuple[int, int]
    card: Card | None


@dataclass(frozen=True)
class Receipt:
    session: str
    digest: bytes


# Only completed delivery identifiers and fingerprints survive a reconnect.
Receipts = OrderedDict[str, Receipt]


def _required(params: dict, name: str) -> str:
    value = params.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing field")
    return value


def _response(request_id: str, **payload) -> dict:
    return {"type": "res", "id": request_id, "ok": True, "payload": payload}


def _error(request_id: str, code: str) -> dict:
    return {
        "type": "res",
        "id": request_id,
        "ok": False,
        "error": {"code": code, "message": "Player request rejected", "retryable": False},
    }


class Runtime:
    def __init__(self, player: Player, send: Send, *, receipts: Receipts, timeout: float = 80):
        self.player, self.send = player, send
        self.receipts = receipts
        self.timeout = timeout
        self.tables: OrderedDict[str, Session] = OrderedDict()
        self.active: dict[str, tuple[Receipt, asyncio.Task]] = {}
        self.lock = asyncio.Lock()
        self.closed = False
        self.failed = asyncio.Event()

    async def dispatch(self, frame: dict) -> None:
        if frame.get("type") != "req":
            return
        request_id = _required(frame, "id")
        method, params = frame.get("method"), frame.get("params")
        async with self.lock:
            if self.closed:
                return
            if method not in ("chat.send", "chat.inject", "chat.abort", "chat.history"):
                await self.send(_error(request_id, "unknown_method"))
                return
            try:
                if not isinstance(params, dict):
                    raise ValueError("invalid parameters")
                key = _required(params, "session_key")
                if method in ("chat.send", "chat.inject") and key != params.get("bcs_session_id"):
                    raise ValueError("canonical session required")
                if method == "chat.send":
                    await self._start(request_id, key, params)
                    return
                if method == "chat.abort":
                    response = await self._abort(request_id, key, _required(params, "run_id"))
                elif method == "chat.history":
                    limit = params.get("limit", 50)
                    if type(limit) is not int or limit < 0:
                        raise ValueError("invalid history limit")
                    # This worker retains neither ballots nor prompts in a chat transcript.
                    response = _response(request_id, session_key=key, session_id=key, messages=[])
                else:
                    response = _response(request_id)
            except (KeyError, ValueError, TypeError, OverflowError, RecursionError):
                response = _error(request_id, "invalid_request")
            await self.send(response)

    async def _start(self, request_id: str, key: str, params: dict) -> None:
        # State-machine deliveries identify the same run in id and idempotency_key.
        # Direct tasks (including eulogies) explicitly send null for the optional fields.
        rid = (
            request_id
            if params.get("idempotency_key") is None
            else _required(params, "idempotency_key")
        )
        text = message_text(params.get("message"))
        receipt = Receipt(key, hashlib.sha256(text.encode()).digest())
        known = self.active[rid][0] if rid in self.active else self.receipts.get(rid)
        if known:
            if known != receipt:
                raise ValueError("conflicting duplicate")
            await self.send(_response(request_id, run_id=rid))
            return
        timeout_ms = params.get("timeout_ms")
        if timeout_ms is not None and (type(timeout_ms) is not int or timeout_ms <= 0):
            raise ValueError("bad deadline")
        budget = self.timeout if timeout_ms is None else min(self.timeout, timeout_ms / 1000)
        session = self.tables.get(key)
        task = parse_task(text, session.card if session else None)
        if session and task.position < session.position:
            raise ValueError("stale phase")
        if len(self.active) >= 64:
            await self.send(_error(request_id, "unavailable"))
            return
        if key not in self.tables and len(self.tables) >= 256:
            active_sessions = {record.session for record, _ in self.active.values()}
            victim = next((sid for sid in self.tables if sid not in active_sessions), None)
            if victim is None:
                await self.send(_error(request_id, "unavailable"))
                return
            del self.tables[victim]
        if session and task.position > session.position:
            # A later phase in the same session supersedes any unfinished earlier decisions.
            for old, (record, _) in list(self.active.items()):
                if record.session == key:
                    await self._cancel(old)
        card = task.card or (session.card if session else None)
        self.tables[key] = Session(key, task.position, card)
        self.tables.move_to_end(key)
        # BCS gives each delivery a unique ID. Publish its ACK before scheduling anything.
        await self.send(_response(request_id, run_id=rid))
        work = asyncio.create_task(self._execute(rid, task, budget))
        self.active[rid] = receipt, work
        work.add_done_callback(self._finished)

    def _finished(self, work: asyncio.Task) -> None:
        if not work.cancelled() and work.exception() is not None:
            # A failed terminal write must end this connection, never cause a second event.
            self.failed.set()

    async def _execute(self, rid: str, task: Task, budget: float) -> None:
        model = asyncio.create_task(self.player.answer(task))
        try:
            # wait() bounds the run even if the provider catches CancelledError and returns late.
            done, _ = await asyncio.wait({model}, timeout=budget)
            if not done:
                raise TimeoutError
            answer = model.result()
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            fields = {"state": "error", "errorCode": "CANCELLED", "errorMessage": "Model stopped"}
        except Exception as exc:
            code = "TIMEOUT" if isinstance(exc, TimeoutError) else "MODEL_ERROR"
            log.warning("Player %s failed (%s)", task.kind, code)
            fields = {"state": "error", "errorCode": code, "errorMessage": "Decision failed"}
        else:
            fields = {"state": "final", "content": answer, "stopReason": "complete"}
        finally:
            if not model.done():
                model.cancel()
            # Consume discarded exceptions without logging private model data.
            model.add_done_callback(_discard)
        async with self.lock:
            if (
                not self.closed
                and rid in self.active
                and self.active[rid][1] is asyncio.current_task()
            ):
                await self._terminal(rid, **fields)

    def _seal(self, rid: str) -> Receipt:
        receipt, _ = self.active.pop(rid)
        self.receipts[rid] = receipt
        if len(self.receipts) > 2048:
            self.receipts.popitem(last=False)
        return receipt

    async def _terminal(self, rid: str, **fields) -> None:
        receipt = self._seal(rid)
        payload = {
            "runId": rid,
            "sessionId": receipt.session,
            "seq": 1,
            "ts": time.time_ns() // 1_000_000,
            **fields,
        }
        await self.send({"type": "event", "event": "chat", "seq": 1, "payload": payload})

    async def _cancel(self, rid: str) -> None:
        work = self.active[rid][1]
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        await self._terminal(rid, state="aborted", stopReason="aborted")

    async def _abort(self, request_id: str, key: str, rid: str) -> dict:
        record = self.active[rid][0] if rid in self.active else self.receipts.get(rid)
        if record is None:
            return _error(request_id, "not_found")
        if record.session != key:
            raise ValueError("run belongs to another session")
        ids = []
        if rid in self.active:
            await self._cancel(rid)
            ids.append(rid)
        return _response(request_id, aborted=True, aborted_run_ids=ids)

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
            self.tables.clear()
            pending = []
            for rid, (_, work) in list(self.active.items()):
                self._seal(rid)
                work.cancel()
                pending.append(work)
            await asyncio.gather(*pending, return_exceptions=True)


def _discard(work: asyncio.Task) -> None:
    if not work.cancelled():
        work.exception()
