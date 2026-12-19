"""Transaction-conflict retry for repository writes.

Why this exists: MariaDB/MySQL runs at REPEATABLE READ by default, and under
that level a transaction that READ a row and then UPDATEs it fails with

    1020 (HY000): Record has changed since last read in table '<name>'

if another transaction changed that row in between. The remedy the server
itself documents is "try restarting transaction" — the conflict is transient by
construction, never a defect in the statement.

The condition only became reachable here once runs began executing
concurrently: with one run at a time there was only one writer, so no snapshot
could go stale. Two runs advancing at once both read and write the shared swarm
tables (run, dispatch, agent, round), and their snapshots now cross.

Retrying is the narrow fix and it matches what the server asks for. The
alternative — dropping the deployment to READ COMMITTED — would change
isolation for every query in the process, not just the few serialized writes
that need it.

Scope: decorate repository methods, not individual statements. A retry must
re-run the whole method so it re-reads under a fresh snapshot; wrapping only the
UPDATE would retry against the same stale session and fail again.
"""

from __future__ import annotations

import functools
import random
import time
from typing import Any, Callable, TypeVar

from sqlalchemy.exc import DBAPIError

#: Attempts per call. Small on purpose: a serialization conflict clears as soon
#: as the winning transaction commits, which is sub-millisecond in practice. A
#: conflict that survives several attempts is a real one and should surface.
DEFAULT_ATTEMPTS = 5

#: 1020 = record changed since last read, 1213 = deadlock victim, 1205 = lock
#: wait timeout. All three are "another transaction got in the way", all three
#: are retryable, and all three are what MySQL documents as restart-the-
#: transaction conditions.
_TRANSIENT_ERRNOS = frozenset({1020, 1205, 1213})

F = TypeVar("F", bound=Callable[..., Any])


def _errno_of(exc: BaseException) -> int | None:
    """The MySQL error number carried by a DBAPIError, if any."""
    orig = getattr(exc, "orig", None)
    code = getattr(orig, "errno", None)
    if code is None:
        args = getattr(orig, "args", None)
        if args:
            first = args[0]
            if isinstance(first, int):
                code = first
    return code


def is_transient_conflict(exc: BaseException) -> bool:
    """True when ``exc`` is a retryable MySQL/MariaDB serialization conflict."""
    return _errno_of(exc) in _TRANSIENT_ERRNOS


def retry_on_conflict(
    attempts: int = DEFAULT_ATTEMPTS,
    *,
    base_delay: float = 0.02,
    max_delay: float = 0.25,
) -> Callable[[F], F]:
    """Retry a repository method whose transaction lost a serialization race.

    The pause grows linearly and carries jitter, so several contending writers
    do not retry in lockstep and re-collide.

    Only DBAPIError with a transient errno is retried; every other failure
    propagates on the first attempt, unchanged and unwrapped.
    """

    def decorate(func: F) -> F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            last: BaseException | None = None
            for attempt in range(1, attempts + 1):
                try:
                    return func(*args, **kwargs)
                except DBAPIError as exc:
                    if not is_transient_conflict(exc) or attempt == attempts:
                        raise
                    last = exc
                    delay = min(max_delay, base_delay * attempt)
                    time.sleep(delay + random.uniform(0, base_delay))
            # Unreachable: the loop either returns or re-raises on its last
            # attempt. Kept so a future edit cannot fall through silently.
            raise last if last is not None else RuntimeError(
                "retry_on_conflict exhausted without an exception")

        return wrapper  # type: ignore[return-value]

    return decorate


def retry_repository(cls: type) -> type:
    """Apply :func:`retry_on_conflict` to every public repository method.

    Guarding methods one at a time does not hold up: the conflict follows the
    TABLE, not the statement. The first pass decorated the run and dispatch
    repositories, the run conflict disappeared, and the next run failed on
    ``ac_agent_swarm_agent`` instead. Every swarm repository reads and writes
    rows its siblings also touch, so each one needs the guard — including the
    ones written later.

    Private methods are left alone: they are the helpers public methods call
    inside an already-retried body, and retrying there would just nest.
    """
    for name, attr in list(vars(cls).items()):
        if name.startswith("_") or not callable(attr):
            continue
        # Skip classmethod/staticmethod/property: their accessors are not the
        # thing being retried, and re-wrapping them changes binding behaviour.
        if isinstance(attr, (classmethod, staticmethod, property)):
            continue
        setattr(cls, name, retry_on_conflict()(attr))
    return cls


__all__ = [
    "DEFAULT_ATTEMPTS",
    "is_transient_conflict",
    "retry_on_conflict",
    "retry_repository",
]
