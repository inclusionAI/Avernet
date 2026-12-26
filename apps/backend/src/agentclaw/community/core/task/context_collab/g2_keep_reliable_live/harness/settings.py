"""Injected capacity and timeout bounds for the G2 Collet harness.

The harness scans a page every minute and hands each candidate to a fixed
worker pool. Pool size, queue capacity and every remote deadline are bounded
here so a slow provider call cannot create unbounded asyncio tasks, hold an
unbounded number of database connections or wait forever.

The database ceiling is **not** a harness constant: the composition root reads
the real ``DatabasePlugin`` engine's pool size + overflow (or an explicit
``CONTEXT_COLLAB_HARNESS_DB_POOL_LIMIT`` override) and injects it as
``db_pool_limit``. Startup validation then reserves one connection for the
scanner tick and one for pending-mode recovery, and requires
``workers + reserves <= db_pool_limit``.
"""

from dataclasses import dataclass
from os import environ

from ...errors import ContextCollabValidationError as Invalid


HARNESS_WORKERS_DEFAULT = 4
HARNESS_WORKERS_MAX = 8
HARNESS_QUEUE_CAPACITY_DEFAULT = 200
HARNESS_QUEUE_CAPACITY_MAX = 1000
HARNESS_OBSERVE_TIMEOUT_SECONDS = 5.0
HARNESS_CLAIM_TIMEOUT_SECONDS = 5.0
HARNESS_SEND_TIMEOUT_SECONDS = 60.0
HARNESS_DRAIN_TIMEOUT_SECONDS = 30.0
HARNESS_SCAN_BUDGET_DEFAULT = 200
HARNESS_SCAN_BUDGET_SECONDS = 5.0
SCANNER_CONNECTION_RESERVE = 1
MODE_RECOVERY_CONNECTION_RESERVE = 1

_MAX_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True)
class HarnessSettings:
    """Bounded, dependency-injected harness capacity and timeout values."""

    workers: int = HARNESS_WORKERS_DEFAULT
    queue_capacity: int = HARNESS_QUEUE_CAPACITY_DEFAULT
    observe_timeout_seconds: float = HARNESS_OBSERVE_TIMEOUT_SECONDS
    claim_timeout_seconds: float = HARNESS_CLAIM_TIMEOUT_SECONDS
    send_timeout_seconds: float = HARNESS_SEND_TIMEOUT_SECONDS
    drain_timeout_seconds: float = HARNESS_DRAIN_TIMEOUT_SECONDS
    scan_budget: int = HARNESS_SCAN_BUDGET_DEFAULT
    scan_budget_seconds: float = HARNESS_SCAN_BUDGET_SECONDS
    # Injected real ceiling. None means "not supplied" (direct unit-test
    # construction); production always supplies it from DatabasePlugin.
    db_pool_limit: int | None = None
    scanner_reserve: int = SCANNER_CONNECTION_RESERVE
    mode_recovery_reserve: int = MODE_RECOVERY_CONNECTION_RESERVE

    def __post_init__(self) -> None:
        if (
            type(self.workers) is not int
            or not 1 <= self.workers <= HARNESS_WORKERS_MAX
        ):
            raise Invalid("harness workers must be an integer in 1..8")
        if (
            type(self.queue_capacity) is not int
            or not 1 <= self.queue_capacity <= HARNESS_QUEUE_CAPACITY_MAX
        ):
            raise Invalid("harness queue capacity must be an integer in 1..1000")
        if self.workers > self.queue_capacity:
            raise Invalid("harness queue capacity must cover every worker")
        if type(self.scanner_reserve) is not int or self.scanner_reserve < 0:
            raise Invalid("harness scanner reserve must be a non-negative integer")
        if (
            type(self.mode_recovery_reserve) is not int
            or self.mode_recovery_reserve < 0
        ):
            raise Invalid(
                "harness mode-recovery reserve must be a non-negative integer"
            )
        if self.db_pool_limit is not None:
            if type(self.db_pool_limit) is not int or self.db_pool_limit < 1:
                raise Invalid("harness db pool limit must be a positive integer")
            required = (
                self.workers + self.scanner_reserve + self.mode_recovery_reserve
            )
            if required > self.db_pool_limit:
                raise Invalid(
                    "harness workers plus scanner/mode-recovery reserves "
                    "exceed the injected database pool limit"
                )
        for name in (
            "observe_timeout_seconds",
            "claim_timeout_seconds",
            "send_timeout_seconds",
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
    def from_env(cls, env=None, db_pool_limit: int | None = None) -> "HarnessSettings":
        """Read deployment overrides; malformed values fail fast at startup.

        ``db_pool_limit`` normally comes from the real DatabasePlugin engine.
        ``CONTEXT_COLLAB_HARNESS_DB_POOL_LIMIT`` is an explicit operator
        override for deployments that cannot expose the pool object.
        """

        source = environ if env is None else env

        def number(name, default, cast):
            raw = source.get(name)
            if raw is None or str(raw).strip() == "":
                return default
            try:
                return cast(str(raw).strip())
            except (TypeError, ValueError):
                raise Invalid(f"invalid harness setting {name}") from None

        pool_limit = number(
            "CONTEXT_COLLAB_HARNESS_DB_POOL_LIMIT", db_pool_limit, int
        )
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
            send_timeout_seconds=number(
                "CONTEXT_COLLAB_HARNESS_SEND_TIMEOUT_SECONDS",
                HARNESS_SEND_TIMEOUT_SECONDS,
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
            db_pool_limit=pool_limit,
        )
