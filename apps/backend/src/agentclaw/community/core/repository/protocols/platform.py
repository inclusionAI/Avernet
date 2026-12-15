"""Repository contracts owned by the ``platform`` domain.

Moved here by the ``core/repository`` consolidation. Every member is
``@abstractmethod``: an implementation that omits one fails at construction
naming the missing member, instead of raising ``AttributeError`` at the call
site. Domain imports are ``TYPE_CHECKING``-only — see the module docstring in
``core/repository/README.md`` for why that direction is load-bearing.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Any, Callable, List, Optional, Protocol, Sequence, TYPE_CHECKING, runtime_checkable

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from agentclaw.community.core.quality.models import QualityTaskRecord
    from agentclaw.community.core.session_resources.types import SessionResourceRecord
    from agentclaw.community.core.task_queue.types import (
        ClaimOutcome,
        EnqueueResult,
        TaskRecord,
        TaskStatus,
    )


@runtime_checkable
class TaskQueueRepositoryProtocol(Protocol):
    """Durable store for queued tasks with DB-level single-claimer semantics."""

    # ── enqueue ─────────────────────────────────────────────────────────
    @abstractmethod
    def signal_in_transaction(
        self, *, session: Session, task_type: str, payload: dict, deadline_seconds: int,
        env: str, app: str, idempotency_key: str, trace_id: str | None,
        trace_carrier: dict | None,
    ) -> None:
        """Persist a keyed wake with its work under the caller's serialization fence."""
        ...

    @abstractmethod
    def complete_if_current(self, *, task_id: int, worker_id: str, payload: dict) -> bool: ...

    @abstractmethod
    def retime_pending_timer(
        self,
        *,
        task_type: str,
        idempotency_key: str,
        env: str,
        app: str,
        delay_seconds: int,
        deadline_seconds: int,
        matches: Callable[[TaskRecord], bool],
        business_ext: dict | None = None,
    ) -> bool:
        """Move a scoped, unclaimed future timer in place.

        The row must still be ``PENDING`` with no attempts, unclaimed, and not
        yet due. ``matches`` verifies immutable business identity after the
        SELECT; the UPDATE repeats the same scope predicate and pins the row id.
        ``deadline_seconds`` is relative to now and only extends the deadline.
        """
        ...

    @abstractmethod
    def enqueue(
        self,
        *,
        task_type: str,
        payload: dict,
        delay_seconds: int,
        deadline_seconds: int,
        env: str,
        app: str,
        idempotency_key: Optional[str] = None,
        trace_id: Optional[str] = None,
        trace_carrier: Optional[dict] = None,
    ) -> EnqueueResult:
        """Persist a ``PENDING`` task and return ``(record, created)``.

        ``run_at`` is set to ``now() + delay_seconds`` and ``deadline_at`` to
        ``now() + deadline_seconds``, both computed DB-side. ``payload`` is
        JSON-serialized on write.

        ``app`` names the deployment that owns the row. The table is shared with
        an independently deployed backend, and only that app's own worker will
        ever claim it, so this must be the same value that deployment's
        :meth:`claim_batch` passes — it comes from deployment config, like
        ``env``, and is not a per-call choice.

        **Without a key** (the default) every enqueue creates a distinct row —
        insert-time dedup is opt-in, so un-keyed callers are unaffected by it.

        **With a key** dedup is *active-only*: at most one **live** task per
        ``idempotency_key`` within an ``(env, app, task_type)``. If a live task
        already holds the key, no row is inserted and that task is returned with
        ``created=False``; otherwise a new row is created with ``created=True``.
        Never raises for a plain duplicate. The returned task is always one of
        this app's own — another app's row is never handed back, since the
        caller could not claim it and its work would silently never run.

        Nor for the race around one: if the holder goes terminal between the
        insert losing and the holder being looked up, the key is free again and
        the insert is simply retried. Losing that race repeatedly is bad luck
        rather than an error, and the retry budget is sized so it is not
        mistaken for one. Two cases *do* raise ``RuntimeError`` — both mean the
        enqueue could not be honoured, so neither can be reported as a
        duplicate: a key held by a **terminal** row that never released it
        (an inconsistent row; the message names it), and the key being taken and
        released by other callers on every attempt (sustained churn). While the
        pre-``app`` unique index is still on the table it can also reject a key
        another *app* holds, which surfaces as the second of those.

        A terminal transition (``SUCCEEDED`` / ``FAILED`` / ``TIMED_OUT``)
        **releases** the key, so the same key may legitimately be re-enqueued
        afterwards — which is what makes retry, re-poll, and repeated restart
        work. Scope your key to a generation only when you want the *opposite*.

        Key convention::

            <entity>:<entity_id>[:<qualifier>][:<generation>]
            publish:1234:online_release
            skills_pool:prod:e-9:bot-7

        A key must be non-empty and at most **190 characters** — the stored
        column width. Both are enforced in Python and raise ``ValueError``,
        because the engines disagree about overflow (SQLite ignores the bound,
        strict MySQL errors, non-strict MySQL *silently truncates* and would
        collide two distinct keys). Embed ids with care: some id columns are
        far wider than 190, so hash the variable part rather than letting a
        long id blow the bound.

        When a key is supplied, ``task_type`` must satisfy the same two rules
        (``ValueError`` for either) — it is the other scope column of the dedup
        index, so it decides which key space a row lands in:

        - **no leading or trailing whitespace**, since a padded value shares a
          dedup slot with the unpadded one under PAD SPACE and could suppress a
          legitimate enqueue for it;
        - **at most 100 characters**, the stored column width, since a
          truncating server files the row under the *truncated* scope while the
          holder lookup searches for the full string — the duplicate then
          conflicts with a row it cannot find and raises instead of joining it.

        Un-keyed enqueues are unaffected by both: their
        ``active_idempotency_key`` is ``NULL``, so they never enter the index and
        any ``task_type`` remains acceptable.

        A key must also carry **no leading or trailing whitespace** (also
        ``ValueError``). Internal spacing is untouched and keys are stored
        verbatim; only the ends are constrained, because MySQL/OceanBase
        compare with a PAD SPACE collation under which ``"k1"`` and ``"k1 "``
        are the *same* index entry while SQLite keeps them apart. Rejecting
        such keys makes the collision unreachable rather than relying on a
        NO PAD collation being available.

        One edge worth knowing: a task whose deadline has passed but which no
        worker has scanned yet is still non-terminal, so it still holds its key
        and a duplicate enqueue joins it. The next claim scan retires it
        ``TIMED_OUT`` and frees the key. This only bites when the worker is down
        or behind by longer than the task's own deadline.

        ``trace_id`` / ``trace_carrier`` record which request asked for this
        work, so the execution can log under that request's trace minutes later
        (see ``TaskQueueService.enqueue``). Both are stored verbatim and read by
        nobody on the write path: they are in no index, no predicate, and no
        uniqueness rule, so they cannot change which row exists or which task is
        joined. ``trace_carrier`` is JSON-serialized on write, exactly like
        ``payload``, and is opaque to this layer — its keys belong to the tracer.

        **A keyed duplicate keeps the original's trace**, because it inserts no
        row at all: the caller is handed the live task, whose trace is the one
        that created it. That is the honest record — the work runs once, under
        the trace that caused it to exist — and the joining request is not
        silently lost either, since ``enqueue`` logs the join with both trace
        ids so the second request can still be followed to the task that
        absorbed it.
        """
        ...

    # ── claim (the single-winner CAS) ───────────────────────────────────
    @abstractmethod
    def claim_batch(
        self,
        *,
        worker_id: str,
        env: str,
        app: str,
        limit: int,
        lease_seconds: int,
    ) -> List[TaskRecord]:
        """Atomically claim up to ``limit`` due tasks for ``worker_id``.

        Eligible = ``env`` and ``app`` match, ``run_at <= now()``, and the row is
        either ``PENDING`` or a ``RUNNING`` row whose ``lease_expires_at <=
        now()``.

        ``app`` is what keeps two backends sharing this table apart: a row
        belonging to another app is never claimed, never retired ``TIMED_OUT``,
        and never returned, whatever its state.
        A claimed row is flipped to ``RUNNING`` with ``claimed_by = worker_id``,
        ``lease_expires_at = now() + lease_seconds`` and ``attempts += 1``.

        An eligible candidate whose ``deadline_at <= now()`` is marked
        ``TIMED_OUT`` (terminal) instead of claimed, and is **not** returned —
        so a caller only ever receives tasks still within their deadline.

        Returns only the rows this worker actually won. Racing workers that
        targeted the same rows get fewer results, never duplicates.

        When more rows are eligible than ``limit`` allows, reclaimable ones --
        ``RUNNING`` with a lapsed lease -- are taken ahead of due ``PENDING``
        ones, both drawing on that one ``limit``. Due work has the next poll;
        a row abandoned by a worker that died holding it has no other path back.
        """
        ...

    @abstractmethod
    def claim_batch_reporting_retired(
        self,
        *,
        worker_id: str,
        env: str,
        app: str,
        limit: int,
        lease_seconds: int,
    ) -> ClaimOutcome:
        """:meth:`claim_batch`, also answering the rows the scan retired ``TIMED_OUT``.

        Same claim, same retirement; ``won`` is what ``claim_batch`` returns.
        ``retired`` holds each row whose retirement *this* call made (read back
        after its ``UPDATE`` landed), so the worker can run the task type's
        give-up hook for it. A row another worker retired first is not in it.
        """
        ...

    # ── outcome transitions (CAS-guarded on the holder) ─────────────────
    @abstractmethod
    def complete(self, *, task_id: int, worker_id: str) -> bool:
        """Mark a held task ``SUCCEEDED``. Returns ``False`` if this worker no
        longer holds it (lost lease / already terminal)."""
        ...

    @abstractmethod
    def reschedule(
        self,
        *,
        task_id: int,
        worker_id: str,
        delay_seconds: float,
        error: Optional[str] = None,
        business_ext: dict | None = None,
    ) -> bool:
        """Return a held task to ``PENDING`` with ``run_at = now() +
        delay_seconds``, clearing the claim. Records ``error`` in
        ``last_error`` when given (the Retry path; the Reschedule path passes
        ``None``). ``business_ext=None`` preserves progress; a mapping replaces
        it in the same guarded update, including ``{}`` to clear it. Failed
        ownership or deadline retirement must not advance progress. The original
        enqueue payload is never changed by rescheduling.

        If ``now() + delay_seconds >= deadline_at`` the task is marked
        ``TIMED_OUT`` instead of rescheduled (the deadline check is DB-side, so
        a retry whose backoff would overshoot the deadline gives up promptly
        rather than lingering). Returns ``False`` if this worker no longer
        holds the task.
        """
        ...

    @abstractmethod
    def fail(self, *, task_id: int, worker_id: str, error: str) -> bool:
        """Mark a held task terminally ``FAILED`` with ``error``. Returns
        ``False`` if this worker no longer holds it."""
        ...

    @abstractmethod
    def renew_lease(self, *, task_id: int, worker_id: str, lease_seconds: int) -> bool:
        """Extend a held task's lease to ``now() + lease_seconds`` (DB clock).

        CAS-guarded on ``claimed_by == worker_id AND status == RUNNING`` — the same
        holder predicate as the outcome transitions — so a worker that already lost
        its lease to another cannot extend it. Used by the worker's heartbeat to
        keep a long-running handler's claim alive past the base ``lease_seconds``.
        Returns ``False`` if this worker no longer holds the task (its lease
        expired and another worker took over, or it is already terminal)."""
        ...

    # ── diagnosis / tests ───────────────────────────────────────────────
    @abstractmethod
    def get_by_id(self, task_id: int) -> Optional[TaskRecord]:
        """Return the task by id, or ``None``.

        Not app-scoped — an id is unique across apps, and the owner is on the
        returned :class:`TaskRecord` for a caller that needs to check it."""
        ...

    @abstractmethod
    def list_by_status(
        self, *, status: TaskStatus, env: str, app: str
    ) -> List[TaskRecord]:
        """Return all tasks in ``status`` for this ``(env, app)`` (diagnosis /
        tests)."""
        ...

    @abstractmethod
    def find_active_by_idempotency_key(
        self, *, task_type: str, idempotency_key: str, env: str, app: str
    ) -> Optional[TaskRecord]:
        """Return only the live holder of ``idempotency_key``, or ``None``.

        Served by the active-key unique index. Unlike
        :meth:`find_by_idempotency_key` this never falls back to the unindexed
        audit column, so callers that only care about an in-flight timer can
        avoid the scan when the key is missing or terminal.
        """
        ...

    @abstractmethod
    def find_by_idempotency_key(
        self, *, task_type: str, idempotency_key: str, env: str, app: str
    ) -> Optional[TaskRecord]:
        """The newest task enqueued under ``idempotency_key``, live or terminal.

        The read that answers "what became of the work I submitted?" for a
        caller that holds the key but not the task id. ``enqueue`` already
        answers it for a *live* task — it hands the holder back with
        ``created=False`` — but a poll must not enqueue to find out, and the
        interesting answers (declined, timed out) are precisely the terminal
        ones ``enqueue`` no longer sees, because a terminal transition releases
        the key.

        **Two lookups, and the order is the whole performance story.** The live
        one runs first and is served by the existing
        ``UNIQUE (env, app, task_type, active_idempotency_key)`` index. Only
        when it finds nothing does the fallback query the *audit* column
        ``idempotency_key``, which no index covers — terminal rows keep their
        key precisely so this question stays answerable, and giving that column
        an index of its own would be a schema change for a read this rare.

        So: cheap while the work is in flight (which is when something is
        actually polling), and a scan of this ``(env, app)``'s rows once the
        work is over. Callers must keep it that way — reach for this only when
        the durable state your own domain owns cannot answer, and never in a
        loop. ``get_by_id`` is the right read whenever the id is at hand.

        Scoped to ``(env, app, task_type)``, the same scope the key is unique
        within, so it can never hand back another deployment's row. Terminal
        rows accumulate under a key that is re-enqueued later, so the newest is
        returned — that is the generation a caller asking "what became of it?"
        means.
        """


@runtime_checkable
class QualityTaskRepository(Protocol):
    """Protocol for quality task repository implementations.

    Implementation: a single unified ORM body at
    ``plugins.quality_repository.QualityTaskRepository`` (runs on both
    the corp store and SQLite via the injected ``DatabasePlugin``).
    """

    @abstractmethod
    def list_by_conditions(
        self,
        *,
        task_type: str,
        biz_type: str,
        bot_id: str | None = None,
        owner_id: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[QualityTaskRecord], int]:
        """List quality tasks by conditions with pagination.

        Args:
            task_type: Task type filter (required, e.g., "eval")
            biz_type: Business type filter (required, e.g., "service_bot_single")
            bot_id: Optional bot ID filter
            owner_id: Optional owner ID filter
            page: Page number (1-indexed)
            page_size: Page size

        Returns:
            Tuple of (list of records, total count)
        """
        ...

    @abstractmethod
    def get_by_uuid(self, uuid: str) -> QualityTaskRecord | None:
        """Get a quality task by UUID.

        Args:
            uuid: Task UUID

        Returns:
            QualityTaskRecord if found, None otherwise
        """
        ...

    @abstractmethod
    def get_by_id(self, id: int) -> QualityTaskRecord | None:
        """Get a quality task by ID.

        Args:
            id: Task ID (primary key)

        Returns:
            QualityTaskRecord if found, None otherwise
        """
        ...

    @abstractmethod
    def create(
        self,
        *,
        uuid: str | None = None,
        task_type: str,
        biz_type: str,
        bot_id: str | None = None,
        owner_id: str | None = None,
        ext: dict[str, Any] | None = None,
        operator_id: str | None = None,
    ) -> QualityTaskRecord:
        """Create a new quality task.

        Args:
            uuid: Optional task UUID
            task_type: Task type
            biz_type: Business type
            bot_id: Optional bot ID
            owner_id: Optional owner ID
            ext: Optional extension data (JSON)
            operator_id: Optional operator ID

        Returns:
            Created QualityTaskRecord
        """
        ...

    @abstractmethod
    def update_status(
        self, id: int, status: str, ext: dict[str, Any] | None = None
    ) -> QualityTaskRecord | None:
        """Update the status of a quality task.

        Args:
            id: Task ID (primary key)
            status: New status
            ext: Optional extension data to merge/update

        Returns:
            Updated QualityTaskRecord if found, None otherwise
        """
        ...

    @abstractmethod
    def update_ext(self, id: int, ext: dict[str, Any]) -> QualityTaskRecord | None:
        """Update only the ext field of a quality task.

        Args:
            id: Task ID (primary key)
            ext: Extension data to merge/update

        Returns:
            Updated QualityTaskRecord if found, None otherwise
        """
        ...


class ResourceRepositoryProtocol(Protocol):
    """Persistent storage for resources (files, URLs, nodes)."""

    @abstractmethod
    def get_by_id(self, resource_id: str) -> Optional[dict]:
        """Fetch a single resource by primary key, or None."""
        ...

    @abstractmethod
    def get_by_path(self, path: str, bolt_id: Optional[str] = None) -> Optional[dict]:
        """Fetch a FILE resource by its stored filesystem path."""
        ...

    @abstractmethod
    def list_resources(
        self,
        resource_type: Optional[str] = None,
        parent_path: Optional[str] = None,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
        bolt_id: Optional[str] = None,
    ) -> List[dict]:
        """List resources matching the given filters."""
        ...

    @abstractmethod
    def create(self, resource_data: dict) -> dict:
        """Insert a new resource and return the stored representation."""
        ...

    @abstractmethod
    def update(self, resource_id: str, resource_data: dict) -> Optional[dict]:
        """Update fields on an existing resource, or None if missing."""
        ...

    @abstractmethod
    def delete(self, resource_id: str) -> bool:
        """Soft-delete (status=deleted). Returns True if a row was updated."""
        ...

    @abstractmethod
    def delete_many(self, resource_ids: Sequence[str]) -> int:
        """Soft-delete every listed row in one statement; the number of rows updated (0 for no ids)."""
        ...

    @abstractmethod
    def create_many(self, rows: Sequence[dict]) -> List[dict]:
        """Insert every row in one flush, in order; the stored representations (empty for no rows)."""
        ...

    @abstractmethod
    def hard_delete(self, resource_id: str) -> bool:
        """Physically remove the row."""
        ...

    @abstractmethod
    def count_resources(
        self,
        resource_type: Optional[str] = None,
        parent_path: Optional[str] = None,
        user_id: Optional[str] = None,
        status: Optional[str] = None,
        bolt_id: Optional[str] = None,
    ) -> int:
        """Count resources matching the given filters."""
        ...


@runtime_checkable
class SessionResourceRepositoryProtocol(Protocol):
    @abstractmethod
    def create(self, record: SessionResourceRecord) -> SessionResourceRecord: ...

    @abstractmethod
    def get_by_resource_id(self, resource_id: str) -> SessionResourceRecord | None: ...

    @abstractmethod
    def get_owned(
        self,
        resource_id: str,
        owner_id: str,
        bot_id: str,
        session_key_hash: str,
    ) -> SessionResourceRecord | None: ...
    @abstractmethod
    def list_owned(
        self,
        owner_id: str,
        bot_id: str,
        session_key_hash: str,
    ) -> list[SessionResourceRecord]: ...

    @abstractmethod
    def cas_start_materialization(self, **kwargs) -> SessionResourceRecord | None: ...

    @abstractmethod
    def cas_finish_materialization(self, **kwargs) -> SessionResourceRecord | None: ...

    @abstractmethod
    def soft_delete(
        self,
        resource_id: str,
        owner_id: str,
        bot_id: str,
        session_key_hash: str,
    ) -> SessionResourceRecord | None: ...
