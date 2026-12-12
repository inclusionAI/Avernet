"""Repository contracts for the collaboration-task persistence layer.

Every member is ``@abstractmethod`` (an implementation that omits one fails at
construction naming the missing member). Domain imports are ``TYPE_CHECKING``
-only — see ``core/repository/README.md`` for why that direction is load-bearing.
"""

from __future__ import annotations

from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Any, Optional, Protocol, Sequence, runtime_checkable

if TYPE_CHECKING:
    from agentclaw.community.core.task.domain.models import Status
    from agentclaw.community.core.task.repository.types import (
        BbsTaskOverviewRecord,
        TaskArtifactRecord,
        TaskCallbackCorrelationRecord,
        TaskActionLogRecord,
        TaskCallbackRecord,
        TaskInfoRecord,
        TaskNodeRecord,
        TaskNodeRelationRecord,
        TaskNodeRunInfoRecord,
        TaskNodeRunInfoUpdate,
        TaskTrajectoryRecord,
        TrajectoryEventRecord,
    )
    from agentclaw.community.core.task.task_discovery.lock_models import (
        TaskDiscoveryLockRecord,
    )


# Task-list ordering contract shared by the repository layer, service facade and
# both HTTP read mirrors.
TASK_LIST_SORT_CREATE_TIME = "create_time"
TASK_LIST_SORT_FINISH_TIME = "finish_time"
TASK_LIST_SORT_OPTIONS = (TASK_LIST_SORT_CREATE_TIME, TASK_LIST_SORT_FINISH_TIME)
DEFAULT_TASK_LIST_SORT = TASK_LIST_SORT_CREATE_TIME


@runtime_checkable
class TaskInfoRepositoryProtocol(Protocol):
    """Durable store for the ``task_info`` table (task-level record)."""

    @abstractmethod
    def insert(self, record: "TaskInfoRecord") -> "TaskInfoRecord":
        """Insert one row keyed by ``task_id``. Raises ``IntegrityError`` on a
        duplicate ``task_id`` (no upsert — mirror ``task_queue`` insert-then-
        classify-conflict). Returns the stored record (with ``id``/``gmt_*``)."""
        ...

    @abstractmethod
    def get(self, task_id: str) -> Optional["TaskInfoRecord"]:
        """Return the row for ``task_id``, or ``None``."""
        ...

    @abstractmethod
    def get_by_intake_session(self, session_id: str) -> Optional["TaskInfoRecord"]:
        """Return the uniquely created task for an intake session, if any."""
        ...

    @abstractmethod
    def update_status(self, task_id: str, status: "Status") -> bool:
        """Set ``status`` on the row for ``task_id``. Returns ``True`` iff a row
        was updated."""
        ...

    @abstractmethod
    def list_records(
        self,
        status: Optional[Sequence["Status"]] = None,
        *,
        owner_user_id: Optional[str] = None,
        keyword: Optional[str] = None,
        task_ids: Optional[Sequence[str]] = None,
        sort_by: str = DEFAULT_TASK_LIST_SORT,
    ) -> list["TaskInfoRecord"]:
        """Return ordered records, optionally filtered by statuses, owner, keyword, and task IDs.

        ``sort_by=create_time`` (default) orders by initiation time, newest
        first. ``sort_by=finish_time`` orders completed tasks by completion
        time, newest first, with unfinished tasks at the bottom.
        """
        ...

    @abstractmethod
    def list_records_page(
        self,
        status: Optional[Sequence["Status"]] = None,
        *,
        owner_user_id: Optional[str] = None,
        keyword: Optional[str] = None,
        task_ids: Optional[Sequence[str]] = None,
        sort_by: str = DEFAULT_TASK_LIST_SORT,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list["TaskInfoRecord"], int]:
        """Return one ordered page (1-based, ``page_size`` items) plus total count.

        ``status`` accepts a set of runtime states: an empty/None set means no
        filter. ``task_ids`` accepts exact IDs: an empty/None set means no filter.
        ``keyword`` is normalized and applied before count/pagination. Ordering
        follows ``sort_by`` exactly as in :meth:`list_records`."""
        ...

    @abstractmethod
    def list_by_status(
        self,
        status: "Status | Sequence[Status]",
        *,
        gmt_modified_since: Optional[datetime] = None,
        limit: int = 100,
    ) -> list["TaskInfoRecord"]:
        """Rows in one or more statuses, newest ``gmt_modified`` first (dashboard query)."""
        ...

    @abstractmethod
    def list_running_relay(
        self,
        *,
        created_since: datetime,
    ) -> list["TaskInfoRecord"]:
        """Running Relay rows for this environment/app, oldest ``gmt_create`` first."""
        ...


@runtime_checkable
class TaskNodeRepositoryProtocol(Protocol):
    """Durable store for the ``task_node`` table (node spec + status)."""

    @abstractmethod
    def insert(self, record: "TaskNodeRecord") -> "TaskNodeRecord":
        """Insert one node row. A node is inserted once per ``(task_id, node_id)``."""
        ...

    @abstractmethod
    def get(self, task_id: str, node_id: str) -> Optional["TaskNodeRecord"]:
        """Return the node, or ``None``."""
        ...

    @abstractmethod
    def update_status(self, task_id: str, node_id: str, status: "Status") -> bool:
        """Set ``status`` on the node. Returns ``True`` iff a row was updated."""
        ...

    @abstractmethod
    def list_nodes(self, task_id: str) -> list["TaskNodeRecord"]:
        """All nodes for ``task_id``."""
        ...

    @abstractmethod
    def list_by_status(
        self,
        task_id: Optional[str],
        status: "Status | Sequence[Status]",
        *,
        limit: int = 100,
    ) -> list["TaskNodeRecord"]:
        """Nodes in one or more statuses; optionally scoped to ``task_id``."""
        ...


@runtime_checkable
class TaskNodeRunInfoRepositoryProtocol(Protocol):
    """Durable store for ``task_node_run_info`` (1:N by ``retry`` per node)."""

    @abstractmethod
    def insert(self, record: "TaskNodeRunInfoRecord") -> "TaskNodeRunInfoRecord":
        """Insert one run-info row keyed by ``(task_id, node_id, retry)``. Raises
        ``IntegrityError`` on a duplicate of that triple."""
        ...

    @abstractmethod
    def update(
        self,
        task_id: str,
        node_id: str,
        retry: int,
        patch: "TaskNodeRunInfoUpdate",
    ) -> bool:
        """Apply the non-``None`` fields of ``patch`` to the row identified by
        ``(task_id, node_id, retry)``. Writes ``update_time`` when any field
        changes. Returns ``True`` iff a row was updated."""
        ...

    @abstractmethod
    def get_latest(
        self, task_id: str, node_id: str
    ) -> Optional["TaskNodeRunInfoRecord"]:
        """Return the row with ``max(retry)`` for the node, or ``None``."""
        ...

    @abstractmethod
    def get_by_retry(
        self, task_id: str, node_id: str, retry: int
    ) -> Optional["TaskNodeRunInfoRecord"]:
        """Return the exact ``(task_id, node_id, retry)`` row, or ``None``."""
        ...

    @abstractmethod
    def list_by_task(self, task_id: str) -> list["TaskNodeRunInfoRecord"]:
        """All run-info rows for ``task_id``."""
        ...

    @abstractmethod
    def list_by_assignee(
        self, assignee: str, *, limit: int = 100
    ) -> list["TaskNodeRunInfoRecord"]:
        """Rows whose ``assignee`` matches (backs ``idx_assignee``)."""
        ...

    @abstractmethod
    def get_by_session_id(self, session_id: str) -> Optional["TaskNodeRunInfoRecord"]:
        """按 BCS ``session_id`` 查 ``task_node_run_info``(BCN/ClawMind 回调收敛用)。

        ``task_node_run_info.session_id`` = BCS 建群/建 session 返的 session_id;
        BCN/ClawMind 回调的 ``main_session_id`` 同源。据此反查框架 (task_id, node_id)。
        """
        ...


    @abstractmethod
    def list_by_session_id(self, session_id: str) -> list["TaskNodeRunInfoRecord"]:
        """Return session rows ordered newest first for task-panel restoration.

        Callback convergence remains separate because its retry-first lookup has
        a different contract. The auto-increment id is the stable tiebreaker.
        """
        ...

    @abstractmethod
    def list_by_run_mode(
        self,
        run_mode: str,
        *,
        start_time_since: Optional[int] = None,
        limit: int = 100,
    ) -> list["TaskNodeRunInfoRecord"]:
        """Rows in ``run_mode``; optionally ``start_time >= start_time_since``
        (backs ``idx_run_mode_status_time``; this table has no ``status`` column)."""
        ...


@runtime_checkable
class TaskNodeRelationRepositoryProtocol(Protocol):
    """Durable store for ``task_node_relation`` (the decomposition-tree edges)."""

    @abstractmethod
    def add_relations(self, records: list["TaskNodeRelationRecord"]) -> int:
        """Insert all edges. Raises ``IntegrityError`` on a duplicate
        ``(src_node_id, dst_node_id)``. Returns the count inserted."""
        ...

    @abstractmethod
    def list_relations(self, task_id: str) -> list["TaskNodeRelationRecord"]:
        """All edges for ``task_id``."""
        ...

    @abstractmethod
    def children(self, src_node_id: str) -> list["TaskNodeRelationRecord"]:
        """Edges whose parent is ``src_node_id``."""
        ...

    @abstractmethod
    def parents(self, dst_node_id: str) -> list["TaskNodeRelationRecord"]:
        """Edges whose child is ``dst_node_id``."""
        ...


@runtime_checkable
class TaskCallbackRepositoryProtocol(Protocol):
    """Append-only audit store for received task callbacks (``task_callback``)."""

    @abstractmethod
    def insert(self, rec: "TaskCallbackRecord") -> "TaskCallbackRecord":
        """Insert one callback row keyed by ``(run_id, node_id)``. Raises
        ``IntegrityError`` on a duplicate (``node_id`` is NOT NULL)."""
        ...

    @abstractmethod
    def upsert(self, rec: "TaskCallbackRecord") -> "TaskCallbackRecord":
        """Insert-or-refresh the callback row keyed by ``(run_id, node_id)``:
        an existing row's mutable columns are overwritten; absent → insert.
        Used by the callback receive path so replayable callbacks (start then
        result) refresh one row instead of raising on the unique key."""
        ...

    @abstractmethod
    def upsert_error(self, rec: "TaskCallbackRecord") -> "TaskCallbackRecord":
        """解析失败兜底落库:按 ``(run_id, node_id)`` **仅更新 ``exec_error`` + ``extend_props``**,
        保留既有行的其它字段(status/result/execution_graph/main_session_id 等不被覆盖);行不存在 → 插入。
        供 claw_mind 回调解析失败时兜底(错误信息落 exec_error、原始上报数据落 extend_props)。"""
        ...

    @abstractmethod
    def get(self, run_id: str, node_id: str) -> Optional["TaskCallbackRecord"]:
        """Return the callback, or ``None``."""
        ...

    @abstractmethod
    def list_by_session(
        self, main_session_id: str, *, limit: int = 100
    ) -> list["TaskCallbackRecord"]:
        """Callbacks for ``main_session_id`` (backs ``idx_session_id``)."""
        ...

    @abstractmethod
    def get_latest_by_session(
        self,
        main_session_id: str,
    ) -> Optional["TaskCallbackRecord"]:
        """Latest callback for ``main_session_id`` (``gmt_modified``/``id`` desc); ``None`` if absent.

        dashboard 按 root 节点的 BCS ``session_id`` 反查 ``task_callback.execution_graph`` 挂图级用。"""
        ...

    @abstractmethod
    def find_by_event_id(self, event_id: str) -> Optional["TaskCallbackRecord"]:
        """Return the callback row for ``event_id`` or ``None``.

        Backs event-idempotent callback handling: a non-``None`` row with
        ``process_status == "PROCESSED"`` means the event was already applied
        and must be acknowledged without replaying the graph mutation."""
        ...


@runtime_checkable
class TaskGraphRepositoryProtocol(Protocol):
    """Aggregate persistence contract for a complete task graph."""

    @abstractmethod
    def load_graph(self, task_id: str):
        """Hydrate a complete ``TaskExecutionGraph`` or return ``None``."""
        ...

    @abstractmethod
    def create_graph(self, graph, *, runtime_status: "Status"):
        """Persist initial graph state and return its version."""
        ...

    @abstractmethod
    def create_intake_graph(self, task_info, graph, session_id: str) -> int:
        """Atomically persist confirmed TaskInfo and root graph.

        Relay roots run in the already-open intake Bot conversation; only
        successor nodes create Backend delivery intents.
        """
        ...

    @abstractmethod
    def list_pending_delivery_intents(self, *, limit: int = 100) -> list[tuple[str, str]]: ...

    @abstractmethod
    def claim_delivery_intent(
        self, task_id: str, node_id: str, relay_token: str, *, lease_ms: int = 60000,
    ) -> tuple[str, str | None]: ...

    @abstractmethod
    def mark_delivery_intent(
        self, task_id: str, node_id: str, lease_token: str, *, delivered: bool, error: str | None = None,
    ) -> None: ...

    @abstractmethod
    def requeue_delivery_intent(
        self, task_id: str, node_id: str, relay_token: str, *, reason: str,
    ) -> None: ...


    @abstractmethod
    def settle_delivery_intent(
        self, task_id: str, node_id: str, relay_token: str,
    ) -> bool: ...

    @abstractmethod
    def save_graph(
        self,
        graph,
        *,
        expected_version: int,
        runtime_status: "Status",
        action_events: list,
        instance_id: str | None = None,
        callback_audit: "TaskCallbackRecord | None" = None,
        published_artifacts: "list[TaskArtifactRecord] | None" = None,
    ) -> int:
        """Persist graph state and action events with optimistic concurrency.

        When ``callback_audit`` is supplied, the inbound callback audit row is
        written (``process_status='PROCESSED'``) in the **same** transaction as
        the graph mutation, so the audit and the graph effect commit atomically
        and an already-processed ``event_id`` is never re-applied.

        When ``published_artifacts`` is supplied, the immutable artifact
        manifest rows are inserted in the same transaction (spec
        2026-10-20-task-artifact-domain §5.2): any write failure rolls the
        whole graph mutation back; ``None`` keeps the pre-existing surface
        byte-for-byte."""
        ...

    @abstractmethod
    def get_version(self, task_id: str) -> int | None:
        """Return the current graph version for a task."""
        ...

    @abstractmethod
    def next_action_seq(self, task_id: str, node_id: str) -> int:
        """Return the next append-only action sequence for a node."""
        ...

    @abstractmethod
    def load_action_logs(
        self,
        task_id: str,
        *,
        node_id: str | None = None,
        limit: int = 200,
    ) -> dict[str, list]:
        """Load bounded action history grouped by node for diagnostics."""
        ...

    @abstractmethod
    def list_recoverable(self, *, limit: int = 100) -> list[str]:
        """Return non-terminal tasks whose recovery lease is expired."""
        ...

    @abstractmethod
    def acquire_lease(
        self,
        task_id: str,
        *,
        instance_id: str,
        lease_seconds: int,
    ) -> bool:
        """Claim the durable execution lease for one task."""
        ...

    @abstractmethod
    def heartbeat(
        self,
        task_id: str,
        *,
        instance_id: str,
        lease_seconds: int,
    ) -> bool:
        """Extend the durable execution lease owned by this instance."""
        ...

    @abstractmethod
    def release_lease(self, task_id: str, *, instance_id: str) -> bool:
        """Release the durable execution lease owned by this instance."""
        ...

    @abstractmethod
    def claim_bbs_owner(self, task_id: str, bot_id: str) -> bool:
        """Atomically claim the BBS relay root owner across instances.

        Returns ``True`` if ``bot_id`` now holds the claim (first claimer or
        idempotent re-claim), ``False`` if another bot already holds it.
        """
        ...

    @abstractmethod
    def release_bbs_owner(self, task_id: str, bot_id: str) -> bool:
        """Release a BBS relay claim held by ``bot_id``."""
        ...

    @abstractmethod
    def list_bbs_tasks_overview(
        self,
        page: int = 1,
        page_size: int = 20,
        *,
        search_word: str | None = None,
        status: str | None = None,
    ) -> "tuple[list[BbsTaskOverviewRecord], int]":
        """List one page (1-based) of BBS relay runs: ``task_node_run_info`` (run_mode='bbs')
        ⋈ ``task_node`` on (task_id, node_id), with ``task_info.owner_bot_id`` attached as
        ``publisher`` (batch-looked-up by task_id; missing task_info → ``None``). Returns
        ``(records, total)``: ``total`` is the filtered row count, ``records`` the stable
        ``(task_id, node_id)``-ordered page slice (LIMIT/OFFSET). Optional filters (None → no
        filter): ``status`` (single value, equals ``task_node.status``); ``search_word``
        (case-insensitive LIKE on ``task_node.task_spec`` or ``task_node_run_info.extend_props``).
        Read-only overview projection feeding ``GET /openapi/v1/collaboration/tasks/bbs/list``."""
        ...


@runtime_checkable
class TaskActionLogRepositoryProtocol(Protocol):
    """Append-only persistence contract for high-volume task actions."""

    @abstractmethod
    def append_many(self, events: list["TaskActionLogRecord"]) -> int:
        """Append action records atomically and return the inserted count."""
        ...

    @abstractmethod
    def list_by_task(
        self,
        task_id: str,
        *,
        node_id: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list["TaskActionLogRecord"]:
        """Return bounded diagnostic action history."""
        ...


@runtime_checkable
class TaskDiscoveryLockRepositoryProtocol(Protocol):
    """Protocol for the task-discovery per-bot distributed lock repository.

    The lock is keyed on ``(env, bot_id, discovery_date)`` and backed by a
    UNIQUE constraint on ``ac_task_discovery_lock`` — that constraint is the
    guard. A single unified ORM body
    (``TaskDiscoveryLockRepository``) runs on both prod OceanBase and local
    SQLite via the injected DatabasePlugin.

    This is structurally identical to ``BotRestartLockRepositoryProtocol``,
    differing only in the lock key dimensions: ``discovery_date`` replaces
    ``entity_id``, and ``holder`` (hostname) replaces ``holder_user_id``.
    """

    @abstractmethod
    def acquire(
        self,
        env: str,
        bot_id: str,
        discovery_date: str,
        holder: str,
    ) -> Optional["TaskDiscoveryLockRecord"]:
        """Acquire the lock by inserting a row.

        Stamps a random ``lock_token`` (fencing token) on the row and returns
        the inserted record (carrying that token) on success, or ``None`` if a
        row for ``(env, bot_id, discovery_date)`` already exists (UNIQUE
        violation). The caller must keep the token and pass it to ``release``
        so a delete only ever removes the exact row it acquired.
        """
        ...

    @abstractmethod
    def get_if_stale(
        self,
        env: str,
        bot_id: str,
        discovery_date: str,
        ttl_seconds: int,
    ) -> Optional["TaskDiscoveryLockRecord"]:
        """Return the lock row only if it is older than ``ttl_seconds``.

        Staleness is evaluated DB-side (comparing ``gmt_create`` against the
        database clock) to avoid app/DB clock-skew. Returns ``None`` when no
        row exists or the existing row is still fresh.
        """
        ...

    @abstractmethod
    def release(
        self,
        env: str,
        bot_id: str,
        discovery_date: str,
        lock_token: str,
    ) -> bool:
        """Release the lock by hard-deleting the row — only if it's still ours.

        Compare-and-delete: ``DELETE WHERE (env, bot_id, discovery_date)
        matches AND lock_token = :lock_token``. The token guard prevents
        deleting a row that was reaped and re-acquired by another instance
        after this holder lost interest.
        """
        ...


@runtime_checkable
class TaskTrajectoryRepositoryProtocol(Protocol):
    """Durable store for the trajectory旁路采集 tables (REQ-11).

    Independent entity: NO FK / NO query dependency on ``task_action_log`` or
    ``task_callback`` (spec invariant). ``gmt_*`` columns are ``DateTime`` on the
    records (the int↔datetime conversion is NOT done here — the P2 emitter
    supplies datetime on emit, the P4 assembler reads datetime and converts to
    int on read).
    """

    @abstractmethod
    def merge_last_event_ext_info(
        self,
        task_id: str,
        node_id: str,
        key: str,
        value: Any,
    ) -> bool:
        """Merge a NEW key-value pair into the ``ext_info`` of the given
        (task_id, node_id) subtask's **LAST** event row — the only sanctioned
        UPDATE on the append-only events table (exclusively for the analysis
        path's session-msgs materialization, ``key="session_msgs"``).

        Merge semantics: the row may already carry a caller's ext_info envelope
        (``{"schema_v": 1, ...gates' keys...}``) — **never overwrite** it;
        deserialize → set the new key (this key may be re-set with a fresher
        value) → serialize back. Row without ext_info → create a fresh envelope
        ``{"schema_v": 1, key: value}``. Un-mergeable rows (non-empty but
        un-parseable ext_info) are left UNTOUCHED (return ``False`` — we don't
        clobber what we can't read); missing (task, node) rows → ``False``.
        ``gmt_create`` is never touched (it feeds the do_analysis timeline
        fingerprint); only ``gmt_modify`` advances (harmlessly excluded from the
        fingerprint). Returns ``True`` when the merge landed."""
        ...

    @abstractmethod
    def insert_event(self, record: "TrajectoryEventRecord") -> "TrajectoryEventRecord":
        """INSERT one append-only event row (NO idempotency check — duplicate
        emissions may produce duplicate rows, business-accepted; the table has
        no unique constraint). Writes ``gmt_create``/``gmt_modified`` from the
        record when supplied (datetime derived from the domain int-ms by the
        P2 emitter); the ORM ``func.now()`` default is a fallback only.
        ``ext_info``/``analysis`` are raw strings on the record and are
        inserted as-is. Returns the stored record (with ``id``/``gmt_*``)."""
        ...

    @abstractmethod
    def upsert_head(
        self,
        task_id: str,
        *,
        analysis: Optional[str] = None,
    ) -> "TaskTrajectoryRecord":
        """Ensure the per-task head row exists (``task_trajectory`` is unique on
        ``task_id``). If a row already exists, **DO NOT overwrite**
        ``analysis``/``gmt_modified`` — preserve the already-backfilled analysis
        and its mtime (spec: "已有行的 analysis/gmt_modified 不被覆盖"). If absent,
        insert a new head with the passed ``analysis`` (default ``None``) and
        fresh ``gmt_create``/``gmt_modified`` (the ORM ``func.now()`` default
        fires). Returns the existing-or-new record."""
        ...

    @abstractmethod
    def backfill_analysis(
        self,
        task_id: str,
        analysis_json: str,
        *,
        now: Optional[datetime] = None,
    ) -> int:
        """Two-table UPDATE: set ``analysis=analysis_json`` and
        ``gmt_modified=(now or utcnow)`` on BOTH ``task_trajectory`` (WHERE
        ``task_id``) and ``task_trajectory_events`` (WHERE ``task_id``).
        ``gmt_modified`` is set EXPLICITLY in the UPDATE dict (do NOT rely on
        the ORM ``onupdate=func.now()`` — bulk ``Query.update()`` bypasses
        Python-side onupdate callbacks; setting it explicitly is deterministic
        across SQLite + OceanBase). Never touches ``gmt_create``/typed columns/
        ``ext_info``. Returns the total affected rows (head + events)."""
        ...

    @abstractmethod
    def list_events_by_task(self, task_id: str) -> list["TrajectoryEventRecord"]:
        """SELECT all event rows for ``task_id`` ordered by ``gmt_create ASC,
        id ASC``. The ``id`` tiebreaker is REQUIRED — ``gmt_create`` is
        timestamp-second-precision and same-second ties are explicitly accepted
        by the spec, so ``id`` is the deterministic tiebreaker for a stable
        timeline recovery."""
        ...

    @abstractmethod
    def list_head(self, task_id: str) -> Optional["TaskTrajectoryRecord"]:
        """Return the head record for ``task_id`` (the P4 assembler reads the
        head's persisted ``analysis``), or ``None`` when the task has no head
        row yet. Read counterpart of ``upsert_head``."""
        ...


@runtime_checkable
class TaskCallbackCorrelationRepositoryProtocol(Protocol):
    """Durable store for ``task_callback_correlation`` (REQ-P1) — persists the
    callback↔(task, node, retry) correlation across restarts so in-flight
    callbacks arriving after an instance restart can be re-attached to the
    right node by ``event_id``."""

    @abstractmethod
    def upsert_on_register(
        self,
        event_id: str,
        main_session_id: str,
        task_id: str,
        node_id: str,
        retry: int,
    ) -> "TaskCallbackCorrelationRecord":
        """Idempotent on ``event_id``: if a row with ``event_id`` exists, return
        it unchanged (DO NOT duplicate; do not mutate the stored correlation
        fields). Else INSERT a new correlation row. Spec REQ-P1: "在
        TaskLoopCallback 注册时写、回调处理完按 event_id 幂等"."""
        ...

    @abstractmethod
    def find_by_event_id(
        self, event_id: str
    ) -> Optional["TaskCallbackCorrelationRecord"]:
        """Return the correlation row for ``event_id`` or ``None`` when unknown."""
        ...
