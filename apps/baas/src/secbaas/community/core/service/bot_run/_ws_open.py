"""Await a websocket open coroutine with normalised open-stage failures.

The ``websockets`` library (and ``asyncio.wait_for``) may raise a bare
``TimeoutError()`` whose ``str()`` is empty when the TCP connect / HTTP
upgrade stage stalls. Surfacing that raw exception to the upper connection
log produces a "Connect failed: " trailer with no type or message, which
blocks triage.

This helper wraps the open coroutine in ``asyncio.wait_for`` and re-raises
the open stage as self-describing errors, preserving the original via
``raise ... from`` and never including the URI or headers (which may carry
credentials).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Any


async def await_open_connection(
    open_coro: Awaitable[Any],
    *,
    timeout: float,
) -> Any:
    """Await a websocket open coroutine within ``wait_for`` and normalise it.

    Args:
        open_coro: The awaitable returned by ``websockets.connect``.
        timeout: Outer wall-clock budget for the open (TCP connect + HTTP
            upgrade) stage.

    Returns:
        The established websocket connection.

    Raises:
        TimeoutError: With a "websocket open timeout" stage-tagged message when
            the open stage exceeds *timeout*.
        OSError: With a "websocket open failed" message wrapping connection
            layer failures (DNS / TCP / SSL), naming the original type.
    """
    try:
        return await asyncio.wait_for(open_coro, timeout=timeout)
    except TimeoutError as exc:
        raise TimeoutError("websocket open timeout (tcp/http-upgrade stage)") from exc
    except OSError as exc:
        raise OSError(f"websocket open failed: {type(exc).__name__}: {exc}") from exc
