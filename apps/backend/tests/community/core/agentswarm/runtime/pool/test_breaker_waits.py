"""Breaker wait behaviour: an OPEN breaker delays an attempt, never fails it.

Standalone (no app import chain) so it can run without the full dependency set:

    python3 -m pytest tests/community/core/agentswarm/runtime/pool/test_breaker_waits.py
"""

from __future__ import annotations

import asyncio
import time

import pytest

from agentclaw.community.core.agentswarm.runtime.breaker import UpstreamBreaker


class _SliceLost:
    """Minimal stand-in for the pool's slice-lost event."""

    def __init__(self) -> None:
        self._set = False

    def is_set(self) -> bool:
        return self._set

    def set(self) -> None:
        self._set = True


async def _wait_out_breaker(breaker, slice_lost, interval=0.01, limit=2.0):
    """The loop shape used by pool._execute_with_retry, extracted for test.

    Returns "ok" when the breaker reopened, "slice_lost" when the slice died,
    "shed" when the bounded wait expired while the breaker stayed open.
    """
    waited = 0.0
    while not breaker.allow(time.monotonic()):
        if slice_lost.is_set():
            return "slice_lost"
        if waited >= limit:
            return "shed"
        await asyncio.sleep(interval)
        waited += interval
    return "ok"


def _opened_breaker(open_seconds: float) -> UpstreamBreaker:
    b = UpstreamBreaker(failure_threshold=1, open_seconds=open_seconds)
    b.record_failure(time.monotonic(), "timeout")
    assert not b.allow(time.monotonic()), "precondition: breaker is OPEN"
    return b


def test_open_breaker_is_waited_out_not_failed():
    """An OPEN breaker with a short window closes; the attempt proceeds."""
    breaker = _opened_breaker(open_seconds=0.05)
    result = asyncio.run(_wait_out_breaker(breaker, _SliceLost()))
    assert result == "ok", "attempt must wait for the breaker, not be shed"


def test_lost_slice_stops_the_wait():
    """A lost slice ends the wait immediately: no work left to protect."""
    breaker = _opened_breaker(open_seconds=60.0)
    lost = _SliceLost()
    lost.set()
    result = asyncio.run(_wait_out_breaker(breaker, lost))
    assert result == "slice_lost"


def test_bounded_wait_expires_to_a_shed():
    """Past the bound the original fail-fast decision applies."""
    breaker = _opened_breaker(open_seconds=60.0)
    lost = _SliceLost()
    started = time.monotonic()
    result = asyncio.run(_wait_out_breaker(breaker, lost, interval=0.01, limit=0.1))
    assert result == "shed"
    assert time.monotonic() - started >= 0.1
    # Still open: the shed was the bound expiring, not the breaker recovering.
    assert not breaker.allow(time.monotonic())


def test_closed_breaker_does_not_wait():
    breaker = UpstreamBreaker(failure_threshold=5, open_seconds=60.0)
    started = time.monotonic()
    result = asyncio.run(_wait_out_breaker(breaker, _SliceLost()))
    assert result == "ok"
    assert time.monotonic() - started < 0.05


def test_success_reopens_immediately():
    """After a probe success the breaker allows the next call at once."""
    breaker = _opened_breaker(open_seconds=0.01)
    time.sleep(0.02)
    assert breaker.allow(time.monotonic())
    breaker.record_success()
    assert breaker.allow(time.monotonic())


def test_default_wait_covers_one_setup_timeout():
    """The default window must be sized to the failure that opens the breaker.

    A burst of bot creations times out after up to ``setup_timeout`` (900 s) and
    keeps the breaker open until those failures stop arriving. A wait shorter
    than that sheds attempts while the burst is still clearing — which is the
    failure the wait exists to prevent.
    """
    from agentclaw.community.core.agentswarm.config.settings import (
        AgentSwarmOrchestrationConfig,
    )
    from agentclaw.community.core.agentswarm.runtime import pool as pool_mod

    setup_timeout = AgentSwarmOrchestrationConfig().setup_timeout
    wait_max = pool_mod.impl._BREAKER_WAIT_MAX_SECONDS
    assert wait_max >= setup_timeout, (
        f"breaker wait {wait_max}s is shorter than setup_timeout "
        f"{setup_timeout}s: a creation burst would still be clearing when the "
        f"wait expires"
    )


def test_default_wait_fits_the_slice_budget():
    """wait + one attempt must fit inside one slice, or every wait wedges."""
    from agentclaw.community.core.agentswarm.config.settings import (
        AgentSwarmOrchestrationConfig,
    )
    from agentclaw.community.core.agentswarm.runtime import pool as pool_mod

    cfg = AgentSwarmOrchestrationConfig()
    wait_max = pool_mod.impl._BREAKER_WAIT_MAX_SECONDS
    budget = wait_max + cfg.per_attempt_timeout
    assert budget <= cfg.slice_max_seconds, (
        f"wait({wait_max}) + per_attempt({cfg.per_attempt_timeout}) = {budget}s "
        f"exceeds slice_max_seconds({cfg.slice_max_seconds})"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
