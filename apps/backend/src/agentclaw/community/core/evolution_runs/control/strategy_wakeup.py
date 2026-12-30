"""Bounded follow-ups for a dedicated repository strategy session."""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from enum import Enum, auto

from agentclaw.community.log import get_logger

from .strategy_bots import StrategyBotError
from .strategy_resume import ResumeRejected

logger = get_logger()
WAKE_MESSAGE = "继续完成上述任务"
IDLE_SECONDS = 120
POLL_SECONDS = 30
PROBE_TIMEOUT_SECONDS = 30
# Allow a full idle window after a late reply (four more 30s polls).
MAX_INCONCLUSIVE_PROBES = 5
_TOOL_STOPS = ("toolUse", "tool_use", "toolCall", "tool_call")
_DECISIONS = {"candidate", "blocked", "no_change", "候选"}


# Only transport failures from the optional send can reuse a verified reply.
# ResumeRejected retains the public error code but always fails closed.
_RESUME_FAILURES = {
    "strategy_chat_terminated",
    "strategy_terminal_without_reply",
    "strategy_history_unavailable",
    "strategy_resume_unavailable",
    "strategy_resume_mismatch",
}


class SessionState(Enum):
    UNKNOWN = auto()
    BUSY = auto()
    IDLE = auto()


def wakeup_limit(budget: dict) -> int:
    limit = budget.get("max_strategy_wakeups", 1)
    if type(limit) is not int or not 0 <= limit <= 3:
        raise ValueError("invalid_budget")
    return limit


def _decision(text: str, bot=False) -> bool:
    # Only recognize the envelope. The strategy still owns full validation.
    if not isinstance(text, str):
        return False
    if bot:
        # A malformed decision belongs to format repair, never an idle wake.
        return "RSI_FINAL_JSON=" in text or text.lstrip().startswith(("{", "```"))
    # Some transports concatenate progress and the final decision. Preserve the
    # full reply for the strategy, including any preceding progress messages.
    body = text.strip().removesuffix("```").rstrip()
    decoder = json.JSONDecoder()
    end = 0
    value = None
    malformed = 0
    for match in re.finditer(r'\{(?=\s*")', body):
        if match.start() < end:
            continue
        try:
            value, end = decoder.raw_decode(body, match.start())
        except (ValueError, RecursionError):
            malformed += 1
            if malformed >= 32:
                # An ambiguous reply belongs to the strategy validator. Avoid
                # unbounded decoding or sending another message on its behalf.
                return True
            continue
    if end != len(body):
        return False
    return (
        isinstance(value, dict)
        and isinstance(value.get("status"), str)
        and value["status"] in _DECISIONS
    )


async def _history(rpc, key: str, limit: int) -> list:
    data = await rpc("chat.history", sessionKey=key, limit=limit)
    if data.get("sessionKey") != key:
        return []
    messages = data.get("messages")
    if not isinstance(messages, list) or not all(
        isinstance(m, dict) and m.get("sessionKey", key) == key for m in messages
    ):
        return []
    return messages


async def inspect_session(
    rpc, session: str, since_ms: int, *, idle=None, bot=False
) -> tuple[str | None, SessionState]:
    """A missing run alone cannot prove idleness. Require stable terminal history."""
    idle = IDLE_SECONDS if idle is None else idle
    messages = await _history(rpc, session, 250)
    if not messages:
        return None, SessionState.UNKNOWN
    last = messages[-1]
    stamp = last.get("timestamp")
    if type(stamp) is not int or stamp < since_ms:
        return None, SessionState.UNKNOWN
    eligible = len(messages) < 250
    if last.get("role") == "assistant" and last.get("stopReason") in (
        "stop",
        "end_turn",
        "endTurn",
        "completed",
    ):
        parts = last.get("content")
        if isinstance(parts, str):
            parts = [{"type": "text", "text": parts}]
        if not isinstance(parts, list) or any(
            not isinstance(part, dict)
            or part.get("type") in ("tool_use", "toolCall", "tool_call")
            or (part.get("type") == "text" and not isinstance(part.get("text"), str))
            for part in parts
        ):
            return None, SessionState.UNKNOWN
        text = "".join(
            part["text"]
            for part in parts
            if isinstance(part, dict) and part.get("type") == "text"
        )
        if _decision(text, bot):
            return text, SessionState.UNKNOWN
    elif last.get("role") == "assistant" and last.get("stopReason") in _TOOL_STOPS:
        return None, SessionState.BUSY
    elif last.get("role") != "toolResult" or last.get("toolName") != "sessions_yield":
        eligible = False

    # Inspect engine-issued spawn receipts only, never keys quoted by the model.
    children = set()
    for msg in messages:
        if msg.get("role") != "toolResult" or msg.get("toolName") != "sessions_spawn":
            continue
        details = msg.get("details") or {}
        if msg.get("isError"):
            continue
        if not isinstance(details, dict) or not details.get("childSessionKey"):
            try:
                details = json.loads(msg["content"][0]["text"])
            except (KeyError, IndexError, TypeError, ValueError):
                return None, SessionState.UNKNOWN
        key = details.get("childSessionKey") if isinstance(details, dict) else None
        if (
            not isinstance(key, str)
            or ":subagent:" not in key
            or details.get("status") != "accepted"
        ):
            return None, SessionState.UNKNOWN
        children.add(key)
    # An unavailable sibling must not mask positive evidence of active work.
    incomplete = False
    latest = stamp
    for key in children:
        child = await _history(rpc, key, 1)
        if not child:
            incomplete = True
            continue
        role = child[-1].get("role")
        reason = child[-1].get("stopReason")
        if role in ("user", "toolResult") or (
            role == "assistant" and reason in _TOOL_STOPS
        ):
            return None, SessionState.BUSY
        if role != "assistant" or reason not in (
            "stop",
            "end_turn",
            "length",
            "completed",
        ):
            incomplete = True
        child_stamp = child[-1].get("timestamp")
        if type(child_stamp) is int and child_stamp > 0:
            latest = max(latest, child_stamp)
        else:
            incomplete = True

    status = await rpc("chat.resume", sessionKey=session)
    if status.get("resumed") is True:
        return None, SessionState.BUSY
    if (
        incomplete
        or status.get("resumed") is not False
        or status.get("reason") != "NO_ACTIVE_RUN"
    ):
        return None, SessionState.UNKNOWN
    if latest > stamp and time.time() - latest / 1000 < idle:
        # Give the completion notification time to reactivate the parent.
        return None, SessionState.BUSY
    if not eligible or time.time() - latest / 1000 < idle:
        return None, SessionState.UNKNOWN
    tail = await _history(rpc, session, 1)
    if tail and tail[-1] == last:
        return None, SessionState.IDLE
    return None, SessionState.UNKNOWN


async def _bounded_probe(probe, since_ms):
    try:
        async with asyncio.timeout(PROBE_TIMEOUT_SECONDS):
            return await probe(since_ms)
    except StrategyBotError:
        # Revocation, binding changes and denied access must stop the exchange.
        raise
    except Exception as exc:
        # A failed observation never proves idleness. Keep RPC data out of logs.
        logger.warning("Strategy session probe unavailable: %s", type(exc).__name__)
        return None, SessionState.UNKNOWN


async def _observe(task, probe, since_ms):
    """A live send can finish while the auxiliary session socket is stalled."""
    if task.done():
        return await _bounded_probe(probe, since_ms)
    check = asyncio.create_task(_bounded_probe(probe, since_ms))
    try:
        await asyncio.wait({task, check}, return_when=asyncio.FIRST_COMPLETED)
        if check.done():
            return check.result()
        # Recheck the send in the caller before considering any follow-up.
        return None, SessionState.UNKNOWN
    finally:
        if not check.done():
            check.cancel()
        await asyncio.gather(check, return_exceptions=True)


async def run_prompt(
    send: Callable[[str, int], Awaitable[str]],
    probe: Callable[[int], Awaitable[tuple[str | None, SessionState]]],
    prompt: str,
    limit: int,
    *,
    deadline: float | None = None,
    idle=None,
    bot=False,
) -> str:
    """One slot owner, one shared outer deadline. Never retry a failed send."""
    if limit == 0:
        return await send(prompt, 0)
    saved = ""
    loop = asyncio.get_running_loop()
    for attempt in range(limit + 1):
        # Reserve time to drain an optional send and recheck the run fence.
        cutoff = None
        if saved and deadline is not None:
            remaining = deadline - loop.time()
            if remaining <= PROBE_TIMEOUT_SECONDS:
                return saved
            cutoff = deadline - PROBE_TIMEOUT_SECONDS
        since_ms = int(time.time() * 1000)
        task = asyncio.create_task(
            send(prompt if not attempt else WAKE_MESSAGE, attempt)
        )
        try:
            async with asyncio.timeout_at(cutoff):
                result, follow_up = await _wait_for_turn(
                    task, probe, since_ms, attempt == limit, deadline, idle, bot
                )
        except TimeoutError:
            if not saved:
                raise
            return saved
        except (ResumeRejected, PermissionError):
            raise
        except Exception as exc:
            # Only a failed optional send may fall back. Never suppress
            # failures from observation, cancellation or identity checks.
            if (
                not saved
                or not task.done()
                or task.cancelled()
                or task.exception() is not exc
                or (
                    isinstance(exc, StrategyBotError)
                    and str(exc) not in _RESUME_FAILURES
                )
            ):
                raise
            logger.warning("Strategy follow-up failed: %s", type(exc).__name__)
            return saved
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if result and result.strip():
            saved = result
        if not follow_up:
            return saved
        if attempt == limit:
            if saved:
                return saved
            raise ValueError("strategy_wakeups_exhausted")
    raise AssertionError("unreachable")


async def _wait_for_turn(
    task, probe, since_ms, last_attempt, deadline, idle, bot
) -> tuple[str, bool]:
    """Return the best reply for this turn and whether idle was verified."""
    inconclusive = 0
    delay = IDLE_SECONDS if idle is None else idle
    loop = asyncio.get_running_loop()
    while True:
        next_probe = loop.time() + delay
        await asyncio.wait({task}, timeout=delay)
        if task.done():
            reply = task.result()
            if _decision(reply, bot) or last_attempt:
                return reply, False
            if (
                reply
                and deadline is not None
                and next_probe + PROBE_TIMEOUT_SECONDS >= deadline
            ):
                return reply, False
            await asyncio.sleep(max(0, next_probe - loop.time()))
        delay = POLL_SECONDS
        recovered, state = await _observe(task, probe, since_ms)
        reply = task.result() if task.done() else None
        if reply is not None and (_decision(reply, bot) or last_attempt):
            return reply, False
        if recovered is not None:
            return recovered, False
        if state is SessionState.BUSY:
            inconclusive = 0
        elif state is SessionState.IDLE:
            return reply or "", True
        elif reply:
            inconclusive += 1
            if inconclusive >= MAX_INCONCLUSIVE_PROBES:
                return reply, False
