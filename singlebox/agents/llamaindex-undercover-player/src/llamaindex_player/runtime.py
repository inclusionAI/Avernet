"""BCN V3 request adapter: exact-run cancellation and one terminal result per run."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .domain import Player
from .envelope import PrivateSeat, parse_task, text_content

log = logging.getLogger(__name__)
Send = Callable[[dict], Awaitable[None]]


def _consume_detached_task(task: asyncio.Task) -> None:
    """Retrieve a detached task's outcome so a stuck model call cannot crash the runtime."""
    if task.cancelled():
        return
    try:
        error = task.exception()
    except asyncio.CancelledError:
        return
    if error is not None:
        log.warning("Detached player task ended with %s", type(error).__name__)


@dataclass
class Run:
    session: str
    deadline: float = 0.0
    work: asyncio.Task | None = None
    watchdog: asyncio.Task | None = None
    terminal: bool = False
    aborted: bool = False
    expired: bool = False
    seq: int = 0


class Runtime:
    def __init__(
        self,
        player: Player,
        send: Send,
        *,
        private_seats: dict[str, PrivateSeat],
        player_timeout: float,
        max_records: int = 1024,
        cancel_timeout: float = 2.0,
    ):
        self.player, self.send = player, send
        self.runs: OrderedDict[str, Run] = OrderedDict()
        self.private = private_seats
        self.player_timeout = player_timeout
        self.max_records = max_records
        self.cancel_timeout = cancel_timeout
        self.lock = asyncio.Lock()
        self.closed = False

    async def response(self, request_id: str, payload: dict) -> None:
        await self.send({"type": "res", "id": request_id, "ok": True, "payload": payload})

    async def error(self, request_id: str, code: str, message: str) -> None:
        await self.send(
            {
                "type": "res",
                "id": request_id,
                "ok": False,
                "error": {"code": code, "message": message, "retryable": False},
            }
        )

    @staticmethod
    def session(params: dict) -> str:
        session = params.get("bcs_session_id")
        if not isinstance(session, str) or not session or params.get("session_key") != session:
            raise ValueError("V3 requires matching canonical session_key and bcs_session_id")
        return session

    async def dispatch(self, frame: dict) -> None:
        if frame.get("type") != "req":
            return
        request_id, method = frame.get("id"), frame.get("method")
        params = frame.get("params", {})
        if not isinstance(request_id, str) or not isinstance(params, dict):
            raise ValueError("Invalid request frame")
        try:
            if method == "chat.send":
                await self.start(request_id, params)
            elif method == "chat.inject":
                self.session(params)
                # No broadcast accumulation: only the referee's explicit node input is used.
                await self.response(request_id, {})
            elif method == "chat.abort":
                await self.abort(request_id, params)
            elif method == "chat.history":
                key = params.get("session_key")
                if not isinstance(key, str) or not key:
                    raise ValueError("Missing session_key")
                # Deliberately no persistent transcript; private instructions are never exposed.
                await self.response(request_id, {"session_key": key, "messages": []})
            else:
                await self.error(request_id, "unknown_method", "Unsupported player method")
        except (ValueError, KeyError, TypeError):
            await self.error(request_id, "invalid_request", "Invalid or unsupported player task")
        except Exception as error:
            # Isolate unexpected request failures so one session cannot tear down the connection.
            log.warning("Player request %s failed with %s", request_id, type(error).__name__)
            await self.error(request_id, "internal_error", "Player request failed")

    async def start(self, request_id: str, params: dict) -> None:
        session = self.session(params)
        if self.closed:
            raise ValueError("Runtime closed")
        # Retain BCS's unique delivery ID as run ID so V3 events and aborts share the same scope.
        if request_id in self.runs:
            if self.runs[request_id].session != session:
                raise ValueError("Delivery ID reused across sessions")
            await self.response(request_id, {"run_id": request_id})
            return
        if len(self.runs) >= self.max_records:
            done = next((key for key, run in self.runs.items() if run.terminal), None)
            if done is None:
                await self.error(request_id, "unavailable", "Too many active player tasks")
                return
            self.runs.pop(done)
        task = parse_task(text_content(params.get("message")), self.private.get(session))
        if task.word:
            if session not in self.private and len(self.private) >= self.max_records:
                raise ValueError("Session capacity reached; restart with a new identity state")
            self.private[session] = PrivateSeat(task.seat, task.word)
        run_id, run = request_id, Run(session)
        self.runs[run_id] = run
        await self.response(request_id, {"run_id": run_id})
        deadline_seconds = self.player_timeout
        timeout_ms = params.get("timeout_ms")
        if isinstance(timeout_ms, (int, float)) and not isinstance(timeout_ms, bool):
            deadline_seconds = min(deadline_seconds, timeout_ms / 1000)
        deadline_seconds = max(0.001, deadline_seconds)
        run.deadline = asyncio.get_running_loop().time() + deadline_seconds
        run.work = asyncio.create_task(self.execute(run_id, task, deadline_seconds))
        run.watchdog = asyncio.create_task(self.expire(run_id, deadline_seconds))

    async def require_current(self, run_id: str) -> bool:
        """Reject a result once the run was aborted, timed out or already terminated."""
        async with self.lock:
            run = self.runs[run_id]
            if (
                self.closed
                or run.terminal
                or run.aborted
                or asyncio.get_running_loop().time() >= run.deadline
            ):
                return False
            return True

    async def expire(self, run_id: str, delay: float) -> None:
        await asyncio.sleep(delay)
        run = self.runs.get(run_id)
        if run is None or run.terminal or run.aborted:
            return
        async with self.lock:
            if run.terminal or run.aborted:
                return
            run.expired = True
        if run.work and not run.work.done():
            run.work.cancel()
        await self.emit(
            run_id,
            "error",
            errorCode="PLAYER_TIMEOUT",
            errorMessage="Player task exceeded its deadline",
        )

    def stop_watchdog(self, run: Run) -> None:
        watchdog = run.watchdog
        if watchdog is not None and not watchdog.done() and watchdog is not asyncio.current_task():
            watchdog.cancel()

    async def emit(self, run_id: str, state: str, **fields) -> bool:
        # Serialize terminal publication against cancellation. Never publish model deltas.
        async with self.lock:
            run = self.runs[run_id]
            if self.closed or run.terminal or (run.aborted and state != "aborted"):
                return False
            if state == "final" and (
                run.expired or asyncio.get_running_loop().time() >= run.deadline
            ):
                return False
            run.seq += 1
            run.terminal = True
            await self.send(
                {
                    "type": "event",
                    "event": "chat",
                    "seq": run.seq,
                    "payload": {
                        "runId": run_id,
                        "sessionId": run.session,
                        "seq": run.seq,
                        "ts": int(time.time() * 1000),
                        "state": state,
                        **fields,
                    },
                }
            )
            self.stop_watchdog(run)
            return True

    async def execute(self, run_id: str, task, deadline_seconds: float) -> None:
        try:
            try:
                async with asyncio.timeout(max(0.001, deadline_seconds)):
                    answer = await self.player.answer(task)
            except TimeoutError:
                await self.emit(
                    run_id,
                    "error",
                    errorCode="PLAYER_TIMEOUT",
                    errorMessage="Player task exceeded its deadline",
                )
                return
            # A model call may ignore the cancellation and still return after the deadline.
            if not await self.require_current(run_id):
                return
            await self.emit(
                run_id,
                "final",
                content=answer.text,
                stopReason="complete",
                usage={"input": answer.input_tokens, "output": answer.output_tokens},
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            # Provider exceptions may include credentials or private prompts: don't serialize them.
            if asyncio.get_running_loop().time() >= self.runs[run_id].deadline:
                await self.emit(
                    run_id,
                    "error",
                    errorCode="PLAYER_TIMEOUT",
                    errorMessage="Player task exceeded its deadline",
                )
                return
            await self.emit(
                run_id,
                "error",
                errorCode="PLAYER_EXECUTION_FAILED",
                errorMessage="Player model execution or output validation failed",
            )

    async def abort(self, request_id: str, params: dict) -> None:
        run_id = params.get("run_id")
        if not isinstance(run_id, str) or run_id not in self.runs:
            await self.error(request_id, "not_found", "Unknown player run")
            return
        run = self.runs[run_id]
        if params.get("session_key") != run.session:
            await self.error(request_id, "invalid_request", "Run does not belong to session")
            return
        async with self.lock:
            if run.terminal:
                await self.response(request_id, {"aborted": True, "aborted_run_ids": []})
                return
            run.aborted = True
        if run.work:
            run.work.cancel()
            done, pending = await asyncio.wait({run.work}, timeout=self.cancel_timeout)
            if pending:
                # Isolate a model call that ignores cancellation; late output is suppressed by
                # run.aborted / run.terminal and the abandoned task must not break the connection.
                log.warning(
                    "Player task %s did not confirm cancellation within %.2fs; isolating it",
                    run_id,
                    self.cancel_timeout,
                )
                run.work.add_done_callback(_consume_detached_task)
            else:
                await asyncio.gather(run.work, return_exceptions=True)
        await self.emit(run_id, "aborted", stopReason="aborted")
        await self.response(request_id, {"aborted": True, "aborted_run_ids": [run_id]})

    async def close(self) -> None:
        self.closed = True
        for run in self.runs.values():
            self.stop_watchdog(run)
        works = [r.work for r in self.runs.values() if r.work and not r.work.done()]
        for work in works:
            work.cancel()
        if works:
            done, pending = await asyncio.wait(works, timeout=self.cancel_timeout)
            await asyncio.gather(*done, return_exceptions=True)
            for work in pending:
                log.warning(
                    "Player task did not stop within %.2fs during close; isolating it",
                    self.cancel_timeout,
                )
                work.add_done_callback(_consume_detached_task)
