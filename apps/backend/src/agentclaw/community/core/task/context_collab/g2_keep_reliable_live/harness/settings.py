"""Injected capacity and timeout bounds for the G2 Collet harness.

The harness scans a page every minute and hands each candidate to a fixed
worker pool. Both the pool size and the queue capacity are bounded here so a
slow provider call cannot create unbounded asyncio tasks or hold an unbounded
number of database connections.

Defaults are deliberately conservative relative to the MySQL SQLAlchemy
``QueuePool`` this application uses (``pool_size=5`` / ``max_overflow=10`` when
not configured explicitly). Four workers stay inside the five base pool
connections and leave at least one for ordinary product traffic; the hard cap
of eight stays well below the fifteen-connection effective maximum.
"""

from dataclasses import dataclass
from os import environ

from ...errors import ContextCollabValidationError as Invalid


# SQLAlchemy QueuePool defaults used by plugins/community/database.py.
DB_POOL_SIZE = 5
DB_MAX_OVERFLOW = 10
DB_EFFECTIVE_CONNECTIONS = DB_POOL_SIZE + DB_MAX_OVERFLOW

HARNESS_WORKERS_DEFAULT = 4
HARNESS_WORKERS_MAX = 8
HARNESS_QUEUE_CAPACITY_DEFAULT = 200
HARNESS_QUEUE_CAPACITY_MAX = 1000
HARNESS_OBSERVE_TIMEOUT_SECONDS = 5.0
HARNESS_CLAIM_TIMEOUT_SECONDS = 5.0
HARNESS_DRAIN_TIMEOUT_SECONDS = 30.0
HARNESS_SCAN_BUDGET_DEFAULT = 200
HARNESS_SCAN_BUDGET_SECONDS = 5.0

_MAX_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True)
class HarnessSettings:
    """Bounded, dependency-injected harness capacity and timeout values."""

    workers: int = HARNESS_WORKERS_DEFAULT
    queue_capacity: int = HARNESS_QUEUE_CAPACITY_DEFAULT
    observe_timeout_seconds: float = HARNESS_OBSERVE_TIMEOUT_SECONDS
    claim_timeout_seconds: float = HARNESS_CLAIM_TIMEOUT_SECONDS
    drain_timeout_seconds: float = HARNESS_DRAIN_TIMEOUT_SECONDS
    scan_budget: int = HARNESS_SCAN_BUDGET_DEFAULT
    scan_budget_seconds: float = HARNESS_SCAN_BUDGET_SECONDS

    def __post_init__(self) -> None:
        if (
            type(self.workers) is not int
            or not 1 <= self.workers <= HARNESS_WORKERS_MAX
        ):
            raise Invalid("harness workers must be an integer in 1..8")
        if self.workers > DB_EFFECTIVE_CONNECTIONS - 1:
            # Leave at least one effective connection for product traffic.
            raise Invalid("harness workers must stay below the DB pool capacity")
        if (
            type(self.queue_capacity) is not int
            or not 1 <= self.queue_capacity <= HARNESS_QUEUE_CAPACITY_MAX
        ):
            raise Invalid("harness queue capacity must be an integer in 1..1000")
        if self.workers > self.queue_capacity:
            raise Invalid("harness queue capacity must cover every worker")
        for name in (
            "observe_timeout_seconds",
            "claim_timeout_seconds",
            "drain_timeout_seconds",
            "scan_budget_seconds",
        ):
            value = getattr(self, name)
            if type(value) not in (int, float) or not 0 <= value <= _MAX_TIMEOUT_SECONDS:
                raise Invalid(f"harness {name} must be a number in 0..300")
        if (
            type(self.scan_budget) is not int
            or not 0 <= self.scan_budget <= HARNESS_QUEUE_CAPACITY_MAX
        ):
            raise Invalid("harness scan budget must be an integer in 0..1000")

    @classmethod
    def from_env(cls, env=None) -> "HarnessSettings":
        """Read deployment overrides; malformed values fail fast at startup."""

        source = environ if env is None else env

        def number(name, default, cast):
            raw = source.get(name)
            if raw is None or str(raw).strip() == "":
                return default
            try:
                return cast(str(raw).strip())
            except (TypeError, ValueError):
                raise Invalid(f"invalid harness setting {name}") from None

        return cls(
            workers=number("CONTEXT_COLLAB_HARNESS_WORKERS", HARNESS_WORKERS_DEFAULT, int),
            queue_capacity=number(
                "CONTEXT_COLLAB_HARNESS_QUEUE_CAPACITY",
                HARNESS_QUEUE_CAPACITY_DEFAULT,
                int,
            ),
            observe_timeout_seconds=number(
                "CONTEXT_COLLAB_HARNESS_OBSERVE_TIMEOUT_SECONDS",
                HARNESS_OBSERVE_TIMEOUT_SECONDS,
                float,
            ),
            claim_timeout_seconds=number(
                "CONTEXT_COLLAB_HARNESS_CLAIM_TIMEOUT_SECONDS",
                HARNESS_CLAIM_TIMEOUT_SECONDS,
                float,
            ),
            drain_timeout_seconds=number(
                "CONTEXT_COLLAB_HARNESS_DRAIN_TIMEOUT_SECONDS",
                HARNESS_DRAIN_TIMEOUT_SECONDS,
                float,
            ),
            scan_budget=number(
                "CONTEXT_COLLAB_HARNESS_SCAN_BUDGET",
                HARNESS_SCAN_BUDGET_DEFAULT,
                int,
            ),
            scan_budget_seconds=number(
                "CONTEXT_COLLAB_HARNESS_SCAN_BUDGET_SECONDS",
                HARNESS_SCAN_BUDGET_SECONDS,
                float,
            ),
        )
