"""Value types for the task queue.

- :class:`TaskStatus` — the status **enum** stored in the DB. It is an
  ``enum.Enum`` (not loose string constants) on purpose: introducing a new
  status must be a deliberate edit here, and callers reference members rather
  than magic strings.
- :class:`TaskRecord` — an immutable projection of a ``ac_task_queue`` row
  (``payload`` already deserialized, ``status`` already an enum).
- The handler outcomes (:class:`Complete` / :class:`Reschedule` /
  :class:`Retry` / :class:`Fail`) and the :data:`TaskOutcome` union.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import NamedTuple, Optional, Union


#: The ``app`` an ``ac_task_queue`` row belongs to when nothing names one — the
#: deployed table's column default (``app varchar(32) NOT NULL DEFAULT
#: 'agentclaw'``) and, so the two can never disagree, the default of
#: :class:`~agentclaw.community.di.config.TaskQueueConfig` as well. A deployment
#: that enqueued under one app and claimed under another would simply never run
#: its own work, so the two defaults are pinned together by a test.
DEFAULT_APP = "agentclaw"

#: Stored width of the ``app`` column. Enforced where the value enters — the
#: config provider, which reads the deployment's ``app_name`` — rather than only
#: in the schema, because the engines disagree about overflow exactly as they do
#: for the dedup key: SQLite ignores the bound, a strict MySQL/OceanBase raises,
#: and a non-strict one **silently truncates** — filing every row under a name
#: the claim filter then never matches, so the work is enqueued and never runs.
MAX_APP_LEN = 32

#: Stored width of ``trace_id``. Comfortably above both tracers that write it —
#: SofaTracer's ids are ~31 characters and the community tracer's are a 32-char
#: uuid4 hex — with room for a format that grows. Unlike the idempotency key,
#: an overlong value here is **truncated rather than rejected**: this column is
#: diagnostic, and no diagnostic may cost a caller its enqueue (see
#: ``TaskQueueService._capture_trace``).
MAX_TRACE_ID_LEN = 64


class TaskStatus(str, Enum):
    """Status of an ``ac_task_queue`` row.

    A ``str``-valued enum so members compare/serialize as their plain value
    ("PENDING", …) while still forcing every new status to be declared here.

    Lifecycle: ``PENDING`` --claim--> ``RUNNING`` --outcome--> back to
    ``PENDING`` (reschedule/retry) or a terminal state. ``RUNNING`` with an
    expired lease is treated as abandoned and may be re-claimed.

    Terminal states:
      - ``SUCCEEDED`` — handler reported done.
      - ``FAILED``    — handler gave up (``Fail``), or a wiring error.
      - ``TIMED_OUT`` — the deadline elapsed before completion (distinct from
        a real failure: the work didn't fail, it ran out of time).
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"


#: Statuses that are terminal — never claimed or run again.
TERMINAL_STATUSES = frozenset(
    {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.TIMED_OUT}
)


@dataclass(frozen=True)
class TaskRecord:
    """Immutable projection of a ``ac_task_queue`` row.

    ``payload`` and ``deadline_at`` are always present — a task without work to
    do or without a give-up horizon is not a valid task. Scheduling timestamps
    are produced and compared **DB-side** (see the repository); the values here
    are read back from the DB. ``gmt_create`` / ``gmt_modified`` are
    DB-managed audit columns.
    """

    id: int
    task_type: str
    payload: dict
    status: TaskStatus
    deadline_at: datetime
    run_at: Optional[datetime]
    claimed_by: Optional[str]
    lease_expires_at: Optional[datetime]
    attempts: int
    last_error: Optional[str]
    env: str
    #: The application that owns this task. Set from deployment config at
    #: enqueue and matched by every query that selects work, so one backend
    #: never claims another's rows out of the shared table.
    app: str
    #: The caller-supplied enqueue dedup key, or ``None`` when the caller opted
    #: out. Retained after the task goes terminal (it is the audit value), so
    #: "which task handled key X?" stays answerable. The separate enforcement
    #: column that actually backs the unique index is deliberately not projected
    #: here — it is a storage detail, not part of a task's meaning.
    idempotency_key: Optional[str] = None
    #: The trace id of the request that enqueued this task, for correlation —
    #: the value an operator greps for. Audit/diagnostic only: nothing reads it
    #: to make a decision, and it is ``None`` for work enqueued outside a request
    #: (a handler enqueuing a follow-up, a boot-time enqueue) or under a tracer
    #: that mints no id.
    trace_id: Optional[str] = None
    #: The serialized trace context that ``TaskWorker`` hands back to
    #: ``TracerPlugin.trace_scope`` so the handler runs under the enqueuing
    #: request's trace. Opaque here: its keys belong to the tracer, so nothing in
    #: the queue reads them. Kept alongside ``trace_id`` rather than replacing
    #: it, because the two answer different questions — this one is for the
    #: tracer, ``trace_id`` is for the human reading a log line.
    trace_carrier: Optional[dict] = None
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None
    #: Mutable business progress, separate from the original enqueue payload.
    business_ext: dict | None = None


class EnqueueResult(NamedTuple):
    """Outcome of an enqueue — destructures as ``(record, created)``.

    ``created`` is ``False`` only when a *keyed* enqueue joined a task that was
    already live under the same key; the returned ``record`` is that existing
    task. An un-keyed enqueue always creates a row, so it is always ``True``.

    A ``False`` never hands back a terminal task: terminal transitions release
    the key, so a key that is still held necessarily belongs to a live task.
    """

    record: TaskRecord
    created: bool


# ── Handler outcomes ────────────────────────────────────────────────────────
# What a handler returns. The worker maps each to a repository transition. The
# deadline is enforced DB-side by the repository, so handlers never have to
# watch the clock — a Reschedule/Retry that would land past the deadline is
# turned into TIMED_OUT by the repository.


@dataclass(frozen=True)
class Complete:
    """The work is done. The worker marks the task ``SUCCEEDED`` (terminal)."""

    # A coalescing producer may have signalled new work during this run.
    if_payload_unchanged: bool = False


@dataclass(frozen=True)
class Reschedule:
    """Work isn't done yet — run again after ``delay_seconds`` (the healthy,
    non-error path, e.g. a poller that hasn't reached a terminal state).

    Leaves ``last_error`` untouched. The caller specifies the delay because it
    knows the polling cadence. ``business_ext=None`` preserves the current checkpoint;
    a supplied mapping replaces it atomically, including ``{}`` to clear it.
    """

    delay_seconds: float
    business_ext: dict | None = None


@dataclass(frozen=True)
class Retry:
    """This attempt errored — run again later (the failure path).

    Records ``error`` in ``last_error``. The retry delay is **always** the
    worker's exponential backoff (bounded by min/max); a handler does not pick
    it, since unbounded retries are capped by the deadline, not an attempt
    count.
    """

    error: Optional[str] = None


@dataclass(frozen=True)
class Fail:
    """Give up now — the worker marks the task ``FAILED`` (terminal) with
    ``error`` recorded. Use when the work can never succeed (vs. ``Retry``,
    which tries again, or ``TIMED_OUT``, which is the deadline elapsing)."""

    error: str


#: A handler returns one of these to drive the task's next transition.
TaskOutcome = Union[Complete, Reschedule, Retry, Fail]


class ClaimOutcome(NamedTuple):
    """One claim scan: the rows this worker won, and the rows the scan retired ``TIMED_OUT`` on the way."""

    won: list[TaskRecord]
    retired: list[TaskRecord]
