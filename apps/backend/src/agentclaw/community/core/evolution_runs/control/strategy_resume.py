"""Recover a mounted strategy's dedicated, single-send OpenClaw session."""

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
# The adapter records the start time on a different host. This is a freshness
# guard in addition to the single-send session and pinned run identity.
_CLOCK_SKEW_MS = 15_000


async def resume_strategy_chat(
    session: str,
    sent_at_ms: int,
    open_socket: Callable[[], AbstractAsyncContextManager[Any]],
) -> str:
    """Only reattach. The caller keeps its existing deadline and lease checks."""
    lost_at_ms = int(time.time() * 1000)
    identity = None
    delay = _BACKOFF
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
                            break
                        cached = _terminal(frame, session)
                        if cached and isinstance(cached.get("runId"), str):
                            replayed[cached["runId"]] = cached
                            if len(replayed) > 4:
                                raise StrategyBotError("strategy_resume_mismatch")
                terminal = replayed.get(identity[0])
                logger.info("RSI strategy session reattached")
                while not terminal or terminal.get("runId") != identity[0]:
                    terminal = _terminal(json.loads(await ws.recv()), session)
                if terminal["state"] != "final":
                    raise StrategyBotError("strategy_chat_terminated")
                blocks = (terminal.get("message") or {}).get("content") or []
                return next(
                    (
                        b.get("text", "")
                        for b in reversed(blocks)
                        if b.get("type") == "text"
                    ),
                    "",
                )
        except OSError as exc:
            logger.warning("RSI strategy reconnect pending type=%s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(15.0, delay * 2)


def _terminal(frame: dict, session: str) -> dict | None:
    payload = frame.get("payload")
    if (
        frame.get("type") == "event"
        and frame.get("event") == "chat"
        and isinstance(payload, dict)
        and payload.get("sessionKey") == session
        and payload.get("state") in ("final", "aborted", "error")
    ):
        return payload
    return None


def _confirmed_run(
    frame: dict, sent_at_ms: int, lost_at_ms: int, previous: tuple[str, int] | None
) -> tuple[str, int]:
    payload = frame.get("payload") or {}
    if frame.get("ok") is not True or payload.get("resumed") is not True:
        reason = payload.get("reason") or (frame.get("error") or {}).get("code")
        if reason not in ("NO_ACTIVE_RUN", "CACHE_LIMIT", "AMBIGUOUS_RUN"):
            reason = "UNAVAILABLE"
        logger.warning("RSI strategy resume rejected reason=%s", reason)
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
        raise StrategyBotError("strategy_resume_mismatch")
    if payload.get("state") in ("aborted", "error"):
        raise StrategyBotError("strategy_chat_terminated")
    return run_id, started
