"""Readiness gate for the eval teardown safety net.

``eval_publish`` enqueues an immediate ``eval_teardown`` safety net that must
count the caller's TTL from **container ready**, not from enqueue time. This
module owns the pure decision logic for that watch: it is kept out of
``tasks.py`` (a 1000-line architecture cap) and stays free of I/O so it can be
unit-tested directly.

The handler probes the BaaS publish workflow and hands the observation to
:func:`decide_eval_teardown_watch`; the returned decision tells it whether to
arm the TTL, keep watching, or destroy the environment.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Optional

# Poll cadence while waiting for BaaS to report the container ready.
_EVAL_READY_POLL_SECONDS = 60.0
# Deployment grace window: a workflow that never becomes ready is still reaped
# after this long (floored by the caller's TTL, never shorter).
_EVAL_READY_MAX_WAIT_SECONDS = 3600
# BaaS terminal statuses that mean "no ready container is coming"; the safety
# net cleans up whatever was created instead of watching out the grace window.
_EVAL_READY_FAILED_STATUSES = frozenset({"FAILED", "REJECTED", "REVOKED"})

# One hour to execute after the task becomes eligible (mirrors tasks.py).
STAGE_TASK_DEADLINE_SECONDS = 3600


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_utc(value: object) -> Optional[datetime]:
    """Parse a checkpoint timestamp; a malformed value restarts the watch."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def eval_ready_wait_cap_seconds(ttl_seconds: int) -> int:
    """How long the safety net watches a deployment before giving up on ready."""
    return max(int(ttl_seconds), _EVAL_READY_MAX_WAIT_SECONDS)


def eval_teardown_deadline_seconds(ttl_seconds: int) -> int:
    """Queue give-up horizon for a readiness-gated safety net.

    Worst case readiness is first observed at the end of the deployment grace
    window, after which the full TTL must still elapse before the teardown runs.
    """
    return (
        eval_ready_wait_cap_seconds(ttl_seconds)
        + int(ttl_seconds)
        + STAGE_TASK_DEADLINE_SECONDS
    )


@dataclass(frozen=True)
class EvalTeardownWatchDecision:
    """What the safety-net handler should do with one readiness observation."""

    action: Literal["arm", "watch", "destroy"]
    delay_seconds: float = 0.0
    business_ext: dict[str, Any] = field(default_factory=dict)
    status: str = ""
    probe_error: Optional[str] = None
    grace_seconds: int = 0


def decide_eval_teardown_watch(
    *,
    ttl_seconds: object,
    baas_publish_id: object,
    business_ext: Optional[dict],
    progress: Optional[dict],
    probe_error: Optional[str] = None,
) -> EvalTeardownWatchDecision:
    """Decide the next step from the current BaaS observation.

    ``destroy`` keeps the legacy fixed-delay semantics for payloads without a
    positive ``ttl_seconds`` (explicit teardowns and in-flight rows enqueued
    before this rollout), and reaps failed / never-ready deployments.
    ``arm`` is emitted once BaaS reports ``SUCCESS``: the handler reschedules
    with the caller's full TTL counted from this observation.
    """
    if not _is_positive_int(ttl_seconds):
        # Legacy payload: due time was already encoded by the caller.
        return EvalTeardownWatchDecision(action="destroy")

    ext = dict(business_ext or {})
    if ext.get("armed") is True:
        # Readiness was observed on an earlier run; the TTL has now elapsed.
        return EvalTeardownWatchDecision(action="destroy")

    if not _is_positive_int(baas_publish_id):
        # No workflow id to observe readiness with: fall back to the legacy
        # fixed-delay safety net rather than watching forever.
        return EvalTeardownWatchDecision(action="destroy")

    started_at = _parse_utc(ext.get("ready_wait_started_at")) or _utcnow()
    status = str((progress or {}).get("status") or "")
    if status == "SUCCESS":
        # Container ready: arm the caller's TTL from this observation.
        # Observing at the poll cadence can only lengthen the window.
        return EvalTeardownWatchDecision(
            action="arm",
            delay_seconds=float(ttl_seconds),
            business_ext={
                "armed": True,
                "ready_observed_at": _utcnow().isoformat(),
                "ready_wait_started_at": started_at.isoformat(),
            },
            status=status,
        )
    if status in _EVAL_READY_FAILED_STATUSES:
        # Deployment failed; clean up whatever BaaS created.
        return EvalTeardownWatchDecision(action="destroy", status=status)

    grace_seconds = eval_ready_wait_cap_seconds(int(ttl_seconds))
    if (_utcnow() - started_at).total_seconds() >= grace_seconds:
        # Never observed ready within the deployment grace window: the safety
        # net reaps the environment as it always did.
        return EvalTeardownWatchDecision(
            action="destroy",
            status=status,
            probe_error=probe_error,
            grace_seconds=grace_seconds,
        )

    checkpoint: dict[str, Any] = {"ready_wait_started_at": started_at.isoformat()}
    if probe_error is not None:
        checkpoint["last_probe_error"] = probe_error
    return EvalTeardownWatchDecision(
        action="watch",
        delay_seconds=_EVAL_READY_POLL_SECONDS,
        business_ext=checkpoint,
        status=status,
        probe_error=probe_error,
        grace_seconds=grace_seconds,
    )
