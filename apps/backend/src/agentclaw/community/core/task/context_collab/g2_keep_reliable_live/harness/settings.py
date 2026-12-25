"""Validated, configuration-driven bounds for the G2 supervision work pool.

The scanner, its bounded queue and the fixed worker set are capacity-limited by
two independent ceilings: the database connection pool (scan/claim transactions)
and the external message API (history reads and sends). Values are read from
environment variables so an operator can size them per deployment without a
code change; every value is validated at construction time and an illegal
combination refuses to start instead of silently degrading.

Defaults are deliberately conservative: four workers, a 256-slot queue and the
timeouts listed below. They sit inside the default pool/API ceilings and keep
the existing one-page-per-tick scan (50 candidates) well under the queue bound.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

from ...errors import ContextCollabValidationError as Invalid

# Hard ceilings: no deployment may configure past these absolute values.
MAX_WORKERS = 64
MAX_QUEUE_CAPACITY = 4096
MAX_TIMEOUT_SECONDS = 300.0

_ENV_PREFIX = "CONTEXT_COLLAB_HARNESS_"

_DEFAULTS = {
    "workers": 4,
    "queue_capacity": 256,
    "observe_timeout_seconds": 10.0,
    "claim_timeout_seconds": 5.0,
    "send_timeout_seconds": 30.0,
    "scan_timeout_seconds": 10.0,
    "scan_budget_seconds": 15.0,
    "drain_timeout_seconds": 20.0,
    "db_pool_limit": 10,
    "external_api_concurrency_limit": 16,
    "external_api_queue_limit": 1024,
}


def _read_int(name: str, value: str) -> int:
    # ``int("4.0")``/``int(True)`` masking is not a valid bound; fail closed.
    if isinstance(value, bool) or not str(value).strip().lstrip("+-").isdigit():
        raise Invalid(f"{name} must be an integer")
    return int(value)


def _read_float(name: str, value: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        raise Invalid(f"{name} must be a number") from None
    return parsed


@dataclass(frozen=True)
class HarnessWorkPoolSettings:
    """Immutable work-pool limits and per-stage IO timeouts.

    ``workers`` is the fixed number of consumer tasks. ``queue_capacity`` is the
    hard bound on scheduled-but-unstarted Collets. The three timeout groups are
    intentionally separate because their cancellation semantics differ: a
    read-only observation may be cancelled and retried, a SQL claim cancellation
    leaves a durable claim behind, and a send cancellation must never resend.
    """

    workers: int = _DEFAULTS["workers"]
    queue_capacity: int = _DEFAULTS["queue_capacity"]
    observe_timeout_seconds: float = _DEFAULTS["observe_timeout_seconds"]
    claim_timeout_seconds: float = _DEFAULTS["claim_timeout_seconds"]
    send_timeout_seconds: float = _DEFAULTS["send_timeout_seconds"]
    scan_timeout_seconds: float = _DEFAULTS["scan_timeout_seconds"]
    scan_budget_seconds: float = _DEFAULTS["scan_budget_seconds"]
    drain_timeout_seconds: float = _DEFAULTS["drain_timeout_seconds"]
    db_pool_limit: int = _DEFAULTS["db_pool_limit"]
    external_api_concurrency_limit: int = _DEFAULTS["external_api_concurrency_limit"]
    external_api_queue_limit: int = _DEFAULTS["external_api_queue_limit"]

    def __post_init__(self) -> None:
        for name in (
            "workers",
            "queue_capacity",
            "db_pool_limit",
            "external_api_concurrency_limit",
            "external_api_queue_limit",
        ):
            value = getattr(self, name)
            if type(value) is not int:
                raise Invalid(f"harness {name} must be an integer")
        for name in (
            "observe_timeout_seconds",
            "claim_timeout_seconds",
            "send_timeout_seconds",
            "scan_timeout_seconds",
            "scan_budget_seconds",
            "drain_timeout_seconds",
        ):
            value = getattr(self, name)
            if type(value) not in (int, float) or not 0 < value <= MAX_TIMEOUT_SECONDS:
                raise Invalid(f"harness {name} must be in (0, {MAX_TIMEOUT_SECONDS}]")

        if not 1 <= self.workers <= MAX_WORKERS:
            raise Invalid(f"harness workers must be in 1..{MAX_WORKERS}")
        if not 1 <= self.queue_capacity <= MAX_QUEUE_CAPACITY:
            raise Invalid(f"harness queue_capacity must be in 1..{MAX_QUEUE_CAPACITY}")
        if self.db_pool_limit < 1 or self.external_api_concurrency_limit < 1:
            raise Invalid("harness capacity ceilings must be positive")
        if self.external_api_queue_limit < 1:
            raise Invalid("harness external API queue ceiling must be positive")
        # Concurrency is bounded by both the DB pool (scan/claim) and the
        # provider's concurrent-call quota; the tighter ceiling wins.
        if self.workers > min(
            self.db_pool_limit, self.external_api_concurrency_limit
        ):
            raise Invalid(
                "harness workers exceed the database/API concurrency capacity"
            )
        if self.queue_capacity > self.external_api_queue_limit:
            raise Invalid("harness queue_capacity exceeds the external API capacity")
        # A scan must be able to finish inside its own budget; otherwise the
        # caller is guaranteed to report a budget stop without doing any work.
        if self.scan_budget_seconds < self.scan_timeout_seconds:
            raise Invalid("harness scan budget must cover the scan timeout")

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None
    ) -> HarnessWorkPoolSettings:
        """Read ``CONTEXT_COLLAB_HARNESS_*`` overrides over the safe defaults."""
        source = os.environ if env is None else env
        values: dict[str, object] = dict(_DEFAULTS)
        for name in (
            "workers",
            "queue_capacity",
            "db_pool_limit",
            "external_api_concurrency_limit",
            "external_api_queue_limit",
        ):
            raw = source.get(_ENV_PREFIX + name.upper())
            if raw is not None:
                values[name] = _read_int(name, raw)
        for name in (
            "observe_timeout_seconds",
            "claim_timeout_seconds",
            "send_timeout_seconds",
            "scan_timeout_seconds",
            "scan_budget_seconds",
            "drain_timeout_seconds",
        ):
            raw = source.get(_ENV_PREFIX + name.upper())
            if raw is not None:
                values[name] = _read_float(name, raw)
        return cls(**values)
