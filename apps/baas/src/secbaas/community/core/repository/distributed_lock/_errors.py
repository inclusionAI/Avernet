"""Distributed-lock exception classification helpers.

OceanBase/MySQL-compatible ``1205`` (Lock wait timeout exceeded) is normal
row-lock contention for distributed-lock flows, not a system error: the
acquire path already maps it to ``False`` (``try_acquire_lock``), and the
release path treats it as transient contention with a bounded retry
(``DistributedLockService._release_lock_internal``). Callers classify
exceptions with :func:`is_lock_wait_timeout` instead of string-matching at
each use site.
"""

from sqlalchemy.exc import DatabaseError as SADatabaseError


def is_lock_wait_timeout(exc: Exception) -> bool:
    """Return True for OceanBase/MySQL-compatible lock wait timeouts."""
    if not isinstance(exc, SADatabaseError):
        return False

    orig = getattr(exc, "orig", None)
    errno = getattr(orig, "errno", None)
    if errno == 1205:
        return True

    msg = str(orig or exc).lower()
    args = getattr(orig, "args", ())
    return (
        "lock wait timeout" in msg
        or "lock wait timeout" in " ".join(str(arg).lower() for arg in args)
        or any(arg == 1205 or str(arg) == "1205" for arg in args)
    )
