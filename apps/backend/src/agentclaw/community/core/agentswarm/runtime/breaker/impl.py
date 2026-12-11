"""Upstream circuit breaker (task 12.5) — deterministic state + timestamps.

The breaker guards subagent LLM upstreams from caller-side stampede: when
the upstream is unhealthy, executions fail fast with
``error="upstream_breaker_open"`` instead of stalling runs toward their
deadline with per-attempt timeouts.
"""
from __future__ import annotations

import enum


class BreakerState(enum.StrEnum):
    CLOSED = "closed"
    OPEN = "open"


class UpstreamBreaker:
    """CLOSED/OPEN circuit breaker over consecutive upstream failures.

    Contract (D18-adjacent: closed set is the ``BreakerState`` enum):

    - ``allow(now)`` — CLOSED is always allowed; OPEN is refused until
      ``open_seconds`` have elapsed since it opened, after which the next
      call is allowed as a probe (success closes, failure re-opens).
      ``allow`` itself never mutates state: a probe outcome decides.
    - ``record_success()`` — a fully successful upstream call: closes and
      resets the consecutive-failure count.
    - ``record_failure(now, reason=None)`` — any upstream call failure: while
      CLOSED, ``failure_threshold`` consecutive failures trip to OPEN at ``now``;
      while OPEN, one probe failure re-opens immediately at ``now``.

    Pure state + passed-in timestamps, no clocks and no async, so it is
    deterministic under test. The asyncio runtime is single-threaded, so
    no lock is required.
    """

    def __init__(self, failure_threshold: int, open_seconds: float) -> None:
        self._failure_threshold = failure_threshold
        self._open_seconds = open_seconds
        self._state = BreakerState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None
        # The most recent failure that counted toward the threshold. The
        # breaker's own name says only that the upstream is thought dead; this
        # is what actually killed it, so a shed execution can report the cause
        # instead of the symptom.
        self._last_failure_reason: str | None = None

    @property
    def state(self) -> BreakerState:
        return self._state

    @property
    def consecutive_failures(self) -> int:
        return self._consecutive_failures

    @property
    def last_failure_reason(self) -> str | None:
        """The last recorded failure, or ``None`` before any failure.

        Diagnostics only: nothing branches on this. A shed execution reports it
        beside ``upstream_breaker_open`` so an operator can tell a persona
        setup timeout from a refused chat from a dead database without
        replaying the logs.
        """
        return self._last_failure_reason

    def allow(self, now: float) -> bool:
        if self._state is BreakerState.CLOSED:
            return True
        opened_at = self._opened_at
        if opened_at is None:
            return True
        return (now - opened_at) >= self._open_seconds

    def record_success(self) -> None:
        self._state = BreakerState.CLOSED
        self._consecutive_failures = 0
        self._opened_at = None
        self._last_failure_reason = None

    def record_failure(self, now: float, reason: str | None = None) -> None:
        if reason:
            self._last_failure_reason = reason
        self._consecutive_failures += 1
        if self._state is BreakerState.OPEN:
            self._opened_at = now
            return
        if self._consecutive_failures >= self._failure_threshold:
            self._state = BreakerState.OPEN
            self._opened_at = now