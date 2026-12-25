"""Recover a mounted strategy's dedicated OpenClaw session."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any
from uuid import uuid4

from agentclaw.community.log import get_logger

from .strategy_bots import StrategyBotError

logger = get_logger()
_BACKOFF = 1.0
_SETTLE_ATTEMPTS = 7
_SETTLE_INTERVAL = 15.0
# The adapter records the start time on a different host. This is a freshness
# guard in addition to the dedicated session and pinned run identity.
_CLOCK_SKEW_MS = 15_000


_HARD_FAILURES = {
    "401",
    "403",
    "FORBIDDEN",
    "UNAUTHORIZED",
    "UNAUTHENTICATED",
    "AUTH_REQUIRED",
    "ACCESS_DENIED",
    "PERMISSION_DENIED",
    "NOT_LINKED",
    "NOT_PAIRED",
    "SESSION_MISMATCH",
    "IDENTITY_MISMATCH",
    "BINDING_MISMATCH",
    "CANCELLED",
    "CANCELED",
}


class ResumeRejected(StrategyBotError):
    """An access or identity check failed. Never fall back to a prior reply."""


class NoActiveStrategyRun(StrategyBotError):
    """A fresh history check is still required before any follow-up."""


async def resume_strategy_chat(
    session: str,
    sent_at_ms: int,
    open_socket: Callable[[], AbstractAsyncContextManager[Any]],
) -> str:
    """Only reattach. The caller keeps its existing deadline and lease checks."""
    lost_at_ms = int(time.time() * 1000)
    identity = None
    delay = _BACKOFF
    empty_terminals = 0
    while True:
        try:
            async with open_socket() as ws:
                request_id = uuid4().hex
                await ws.send(
                    json.dumps(
                        {
                            "type": "req",
                            "id": request_id,
                            "method": "chat.resume",
                            "params": {"sessionKey": session},
                        }
                    )
                )
                # Cached final events may precede the attach response. Never
                # accept one on its own, or buffer an unbounded delta stream.
                replayed = {}
                async with asyncio.timeout(30):
                    while True:
                        frame = json.loads(await ws.recv())
                        if frame.get("type") == "res" and frame.get("id") == request_id:
                            identity = _confirmed_run(
                                frame, sent_at_ms, lost_at_ms, identity
                            )
                            state = frame["payload"].get("state")
                            break
                        cached = _terminal(frame, session)
                        if cached and isinstance(cached.get("runId"), str):
                            replayed[cached["runId"]] = cached
                            if len(replayed) > 4:
                                raise StrategyBotError("strategy_resume_mismatch")
                terminal = replayed.get(identity[0])
                logger.info("RSI strategy session reattached")
                if not terminal and state not in (
                    "final",
                    "completed",
                    "done",
                ):
                    while not terminal or terminal.get("runId") != identity[0]:
                        terminal = _terminal(json.loads(await ws.recv()), session)
                if terminal:
                    answer = _final_text(terminal)
                    if answer:
                        return answer
                # A confirmed final can precede persistence. Never take an older
                # assistant draft from behind a tool call or a later user turn.
                async with asyncio.timeout(30):
                    answer = await _history(ws, session, identity)
                if answer:
                    return answer
            empty_terminals += 1
            if empty_terminals >= _SETTLE_ATTEMPTS:
                raise StrategyBotError("strategy_terminal_without_reply")
            await asyncio.sleep(_SETTLE_INTERVAL)
        except PermissionError:
            raise
        except OSError as exc:
            logger.warning("RSI strategy reconnect pending type=%s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(15.0, delay * 2)


def _reply_text(message: object) -> str:
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        return ""
    blocks = message.get("content")
    if isinstance(blocks, str):
        text = blocks
    elif isinstance(blocks, list):
        if any(
            isinstance(block, dict)
            and block.get("type") in ("toolCall", "tool_use", "tool_call")
            for block in blocks
        ):
            return ""
        text = "".join(
            block["text"]
            for block in blocks
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    else:
        return ""
    return text if text.strip() else ""


def _final_text(payload: dict) -> str:
    if payload["state"] != "final":
        raise StrategyBotError("strategy_chat_terminated")
    return _reply_text(payload.get("message"))


def _rpc_payload(frame: dict, unavailable: str) -> dict:
    """Never read a failed response as a reply or proof of an idle session."""
    payload = frame.get("payload")
    error = frame.get("error")
    # An explicit denial takes precedence over an unavailable reason.
    codes = [error.get("code") if isinstance(error, dict) else error]
    if isinstance(payload, dict):
        codes.extend((payload.get("reason"), payload.get("code")))
    if any(
        isinstance(code, (str, int)) and str(code).strip().upper() in _HARD_FAILURES
        for code in codes
    ):
        raise ResumeRejected(unavailable)
    if frame.get("ok") is not True or not isinstance(payload, dict):
        raise StrategyBotError(unavailable)
    return payload


async def _history(ws: Any, session: str, identity: tuple[str, int]) -> str:
    request_id = uuid4().hex
    await ws.send(
        json.dumps(
            {
                "type": "req",
                "id": request_id,
                "method": "chat.history",
                "params": {"sessionKey": session, "limit": 1},
            }
        )
    )
    while True:
        frame = json.loads(await ws.recv())
        terminal = _terminal(frame, session)
        if terminal and terminal.get("runId") == identity[0]:
            answer = _final_text(terminal)
            if answer:
                return answer
        if frame.get("type") == "res" and frame.get("id") == request_id:
            break
    payload = _rpc_payload(frame, "strategy_history_unavailable")
    if payload.get("sessionKey", session) != session:
        raise ResumeRejected("strategy_history_unavailable")
    messages = payload.get("messages")
    if (
        not isinstance(messages, list)
        or not messages
        or not isinstance(messages[-1], dict)
    ):
        return ""
    last = messages[-1]
    timestamp = last.get("timestamp")
    if (
        last.get("role") != "assistant"
        or last.get("runId", identity[0]) != identity[0]
        or last.get("sessionKey", session) != session
        or type(timestamp) is not int
        or timestamp < identity[1]
        or last.get("stopReason") not in ("stop", "end_turn", "endTurn", "completed")
    ):
        return ""
    return _reply_text(last)


def _terminal(frame: dict, session: str) -> dict | None:
    payload = frame.get("payload")
    if (
        frame.get("type") == "event"
        and frame.get("event") == "chat"
        and isinstance(payload, dict)
        and payload.get("sessionKey") == session
        and payload.get("state") in ("final", "aborted", "error")
        and not (payload.get("state") == "final" and payload.get("completed") is False)
    ):
        return payload
    return None


def _confirmed_run(
    frame: dict, sent_at_ms: int, lost_at_ms: int, previous: tuple[str, int] | None
) -> tuple[str, int]:
    payload = _rpc_payload(frame, "strategy_resume_unavailable")
    if payload.get("resumed") is not True:
        reason = payload.get("reason")
        if reason not in ("NO_ACTIVE_RUN", "CACHE_LIMIT", "AMBIGUOUS_RUN"):
            reason = "UNAVAILABLE"
        logger.warning("RSI strategy resume rejected reason=%s", reason)
        if payload.get("resumed") is False and reason == "NO_ACTIVE_RUN":
            raise NoActiveStrategyRun("strategy_resume_unavailable")
        raise StrategyBotError("strategy_resume_unavailable")
    run_id = payload.get("runId")
    started = payload.get("startedAt")
    if (
        not isinstance(run_id, str)
        or not run_id
        or (previous is not None and (run_id, started) != previous)
        or type(started) is not int
        or started < sent_at_ms - _CLOCK_SKEW_MS
        or started > lost_at_ms + _CLOCK_SKEW_MS
    ):
        raise ResumeRejected("strategy_resume_mismatch")
    if payload.get("state") in ("aborted", "error"):
        raise StrategyBotError("strategy_chat_terminated")
    return run_id, started
