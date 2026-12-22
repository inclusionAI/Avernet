"""Classification of database-unavailability errors, kept import-light.

The app-level catch-all (``adapters/http/app.py``) needs one answer from this
module: is this exception the database answering "I am exhausted" rather than
"a request answer"? A pool-exhausted ZDAS/MySQL connection surfaces as
``sqlalchemy.exc.ProgrammingError`` carrying the driver's errno 50009
(``get connection ... pool failed, maxConn:...``), and without this
classification every DB-backed route reports it as an unrelated
500 ``[Unhandled exception]`` — one per route, each filed as a separate
incident, none of them retryable for the caller that sees them.

Import-light on purpose (matching the ``errors_*`` naming exemption in the
adapter-layer gate): the FastAPI surface that consumes this classification
lives in ``app.py``; the rule itself is a pure function over an exception, so
it must be testable without standing up the HTTP stack.
"""
from __future__ import annotations

import sqlalchemy.exc

#: The ZDAS/MySQL pool-exhaustion errno observed on the public surface
#: (``50009 (42601): get connection by primary ... pool failed``).
#: Structured identifier only — ``str`` matching below is the fallback, never
#: the primary key.
_POOL_EXHAUSTION_ERRNO = 50009

#: Driver-signature markers of the same event when ``errno`` is not set.
#: Matched against the *driver's* message, never against ``str(exc)`` —
#: SQLAlchemy's wrapper text embeds the statement and bind params, which are
#: caller data and must not gate a classification.
_POOL_SIGNATURE_MARKERS = ("pool failed", "resource pool timed out")


def db_unavailability_status(exc: BaseException) -> int | None:
    """503 when ``exc`` is a ``DBAPIError`` about database unavailability.

    ``None`` for everything else — a genuine SQL defect (syntax error,
    constraint violation) stays on the 500 unhandled path; so do plain
    ``RuntimeError``/``ValueError`` escapes that merely mention a "pool".

    Only ``sqlalchemy.exc.DBAPIError`` subclasses (``ProgrammingError``
    among them) are considered, and only their ``orig`` driver exception is
    inspected:

    - structured first: ``orig.errno == 50009``;
    - fallback: ``str(orig)`` containing a pool-signature marker
      (case-insensitive). MySQL's SQLSTATE 42601 is deliberately *not* a
      condition of its own — under a PostgreSQL dialect the same code means
      "syntax error", which would misfile a real SQL defect as unavailability.

    The errno pattern mirrors ``core/agentswarm/utils/tx_retry.py``'s
    ``_errno_of`` reading ``orig.errno`` (then ``orig.args[0]``), which is the
    established way this codebase reads a driver error code.
    """
    if not isinstance(exc, sqlalchemy.exc.DBAPIError):
        return None
    orig = getattr(exc, "orig", None)
    if orig is None:
        return None
    if getattr(orig, "errno", None) == _POOL_EXHAUSTION_ERRNO:
        return 503
    signature = str(orig)
    if any(marker in signature.lower() for marker in _POOL_SIGNATURE_MARKERS):
        return 503
    return None
