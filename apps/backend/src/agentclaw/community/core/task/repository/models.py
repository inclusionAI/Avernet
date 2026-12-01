"""ORM models for the 5 collaboration-task tables.

Mirrors ``core/task_queue/repository/models.py``: ``Base`` from ``core/base``,
``with_variant(Integer, "sqlite")`` for autoincrement BIGINT PKs, ``utf8mb4_bin``
on identifier columns in unique keys (so OceanBase PAD-SPACE cannot merge two
distinct ids), and ``Index(..., unique=True)`` for unique keys. OceanBase-only
modifiers (``BLOCK_SIZE``/``LOCAL``/``GLOBAL``) are ORM-unrepresentable and live
only in ``core/task/sql/*.sql``.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.sql import func

from agentclaw.community.core.base import Base
from agentclaw.community.core.task.domain.models import RelationType, Status
from agentclaw.community.core.task.repository.types import (
    TaskArtifactRecord,
    TaskCallbackCorrelationRecord,
    TaskCallbackRecord,
    TaskInfoRecord,
    TaskNodeRecord,
    TaskNodeRelationRecord,
    TaskNodeRunInfoRecord,
    TaskTrajectoryRecord,
    TrajectoryEventRecord,
)
from agentclaw.community.core.task.task_context.task_artifact import content_from_json
from agentclaw.community.utils.app_utils import get_current_executor_app
from agentclaw.community.utils.env_utils import get_current_env

# SQLite autoincrements only on INTEGER PRIMARY KEY; BigInteger renders BIGINT
# and breaks SQLite autoincrement. with_variant keeps BIGINT on MySQL/OceanBase.
AutoIncrementBigInteger = BigInteger().with_variant(Integer, "sqlite")


def _binary_string(length: int):
    """utf8mb4_bin on MySQL so unique-index comparisons are byte-for-byte
    (the default ci collation would fold distinct ids). SQLite stays plain."""
    return String(length).with_variant(
        mysql.VARCHAR(length, collation="utf8mb4_bin"), "mysql"
    )


_TASK_ID = _binary_string(128)
_NODE_ID = _binary_string(128)
_RUN_ID = _binary_string(512)
_SESSION_ID = _binary_string(256)
_ASSIGNEE = _binary_string(1024)
_USER_ID = _binary_string(256)


def _loads(text: Optional[str]) -> Optional[dict[str, Any]]:
    return json.loads(text) if text else None


class TaskInfoModel(Base):
    __tablename__ = "task_info"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    task_id = Column(_TASK_ID, nullable=False)
    intake_session_id = Column(_TASK_ID, nullable=True)
    source_type = Column(String(128), nullable=False)
    owner_user_id = Column(_USER_ID, nullable=False)
    owner_bot_id = Column(_USER_ID, nullable=False)
    execution_config = Column(Text, nullable=True)
    task_spec = Column(Text, nullable=False)
    status = Column(String(64), nullable=False)
    graph_run_id = Column(_RUN_ID, nullable=True)
    graph_loop_round = Column(Integer, nullable=False, default=0)
    env = Column(String(32), nullable=False, default=get_current_env)
    executor_app = Column(String(32), nullable=False, default=get_current_executor_app)
    graph_output = Column(Text, nullable=True)
    graph_extend_props = Column(Text, nullable=True)
    graph_version = Column(BigInteger, nullable=False, default=0)
    lease_owner = Column(String(256), nullable=True)
    harness_owner = Column(String(256), nullable=True)
    lease_until = Column(BigInteger, nullable=True)
    heartbeat_at = Column(BigInteger, nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_task_id", "task_id", unique=True),
        Index("uk_task_info_intake_session", "intake_session_id", unique=True),
        Index("idx_task_info_status", "status", "gmt_modified"),
        Index("idx_task_info_env_status", "env", "status", "gmt_modified"),
        Index("idx_task_info_executor_app_env_status", "executor_app", "env", "status", "gmt_modified"),
    )

    def to_record(self) -> TaskInfoRecord:
        return TaskInfoRecord(
            id=self.id,
            task_id=self.task_id,
            intake_session_id=self.intake_session_id,
            source_type=self.source_type,
            owner_user_id=self.owner_user_id,
            owner_bot_id=self.owner_bot_id,
            execution_config=_loads(self.execution_config),
            task_spec=_loads(self.task_spec),
            status=Status(self.status),
            graph_run_id=self.graph_run_id,
            graph_loop_round=self.graph_loop_round,
            env=self.env,
            executor_app=self.executor_app,
            graph_output=_loads(self.graph_output),
            graph_extend_props=_loads(self.graph_extend_props),
            graph_version=self.graph_version,
            lease_owner=self.lease_owner,
            harness_owner=self.harness_owner,
            lease_until=self.lease_until,
            heartbeat_at=self.heartbeat_at,
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskIntakeSessionModel(Base):
    """One durable, versioned TaskIntakeResult per clarification session."""

    __tablename__ = "task_intake_session"

    session_id = Column(_TASK_ID, primary_key=True, nullable=False)
    owner_user_id = Column(_USER_ID, nullable=False)
    status = Column(String(32), nullable=False)
    result_json = Column(Text, nullable=False)
    version = Column(BigInteger, nullable=False, default=0)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("idx_task_intake_owner", "owner_user_id", "status"),)


class TaskDeliveryIntentModel(Base):
    """Durable single-node dispatch intent; delivery is never a caller retry job."""

    __tablename__ = "task_delivery_intent"

    id = Column(AutoIncrementBigInteger, primary_key=True, autoincrement=True)
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)
    relay_token = Column(String(64), nullable=False)
    env = Column(String(32), nullable=False, default=get_current_env)
    executor_app = Column(String(32), nullable=False, default=get_current_executor_app)
    state = Column(String(32), nullable=False, default="PENDING")
    attempt = Column(Integer, nullable=False, default=0)
    lease_until_ms = Column(BigInteger, nullable=True)
    lease_token = Column(String(64), nullable=True)
    last_error = Column(Text, nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        Index("uk_task_delivery_intent", "task_id", "node_id", unique=True),
        Index("idx_task_delivery_pending", "state", "lease_until_ms"),
        Index("idx_task_delivery_env_pending", "env", "state", "lease_until_ms"),
        Index("idx_task_delivery_executor_app_env_pending", "executor_app", "env", "state", "lease_until_ms"),
    )


class TaskNodeModel(Base):
    __tablename__ = "task_node"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)
    task_spec = Column(Text, nullable=False)
    status = Column(String(64), nullable=False)
    is_deleted = Column(Boolean, nullable=False, default=False, server_default="0")
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_task_node_identity", "task_id", "node_id", unique=True),
        Index("idx_task_status", "task_id", "status"),
    )

    def to_record(self) -> TaskNodeRecord:
        return TaskNodeRecord(
            id=self.id,
            task_id=self.task_id,
            node_id=self.node_id,
            task_spec=_loads(self.task_spec),
            status=Status(self.status),
            is_deleted=bool(self.is_deleted),
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskNodeRunInfoModel(Base):
    __tablename__ = "task_node_run_info"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    node_id = Column(_NODE_ID, nullable=False)
    task_id = Column(_TASK_ID, nullable=False)
    run_mode = Column(String(64), nullable=True)
    assignee = Column(_ASSIGNEE, nullable=True)
    output = Column(Text, nullable=True)
    acceptance_result = Column(Text, nullable=True)
    actual_goal = Column(Text, nullable=True)
    retry = Column(Integer, nullable=False, default=0)
    session_id = Column(_SESSION_ID, nullable=True)
    extend_props = Column(Text, nullable=True)
    start_time = Column(BigInteger, nullable=True)
    update_time = Column(BigInteger, nullable=True)
    end_time = Column(BigInteger, nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_task_node", "task_id", "node_id", "retry", unique=True),
        Index("idx_task", "task_id"),
        Index("idx_assignee", "assignee"),
        Index("idx_run_mode_status_time", "run_mode", "start_time"),
    )

    def to_record(self) -> TaskNodeRunInfoRecord:
        return TaskNodeRunInfoRecord(
            id=self.id,
            node_id=self.node_id,
            task_id=self.task_id,
            run_mode=self.run_mode,
            assignee=self.assignee,
            output=_loads(self.output),
            acceptance_result=_loads(self.acceptance_result),
            actual_goal=_loads(self.actual_goal),
            retry=self.retry,
            session_id=self.session_id,
            extend_props=_loads(self.extend_props),
            start_time=self.start_time,
            update_time=self.update_time,
            end_time=self.end_time,
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskNodeRelationModel(Base):
    __tablename__ = "task_node_relation"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    task_id = Column(_TASK_ID, nullable=False)
    src_node_id = Column(_NODE_ID, nullable=False)
    dst_node_id = Column(_NODE_ID, nullable=False)
    relation_type = Column(
        String(64), nullable=False, default=RelationType.DEPENDENCY.value
    )
    extend_props = Column(Text, nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_src_dst", "task_id", "src_node_id", "dst_node_id", unique=True),
        Index("idx_src", "task_id", "src_node_id"),
    )

    def to_record(self) -> TaskNodeRelationRecord:
        return TaskNodeRelationRecord(
            id=self.id,
            task_id=self.task_id,
            src_node_id=self.src_node_id,
            dst_node_id=self.dst_node_id,
            relation_type=RelationType(self.relation_type),
            extend_props=_loads(self.extend_props),
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskCallbackModel(Base):
    __tablename__ = "task_callback"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    invoker = Column(String(128), nullable=False)
    run_id = Column(_RUN_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)  # D5.1: NOT NULL, varchar(128)
    main_session_id = Column(_SESSION_ID, nullable=False)
    status = Column(String(64), nullable=True)
    orig_callback_data = Column(Text, nullable=False)
    execution_graph = Column(Text, nullable=True)
    result = Column(Text, nullable=True)
    result_success = Column(Boolean, nullable=True)
    exec_error = Column(Text, nullable=True)
    extend_props = Column(Text, nullable=True)
    event_id = Column(String(256), nullable=True)
    process_status = Column(String(64), nullable=True)
    processed_at = Column(DateTime, nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_workflow_instance", "run_id", "node_id", unique=True),
        Index("idx_session_id", "main_session_id"),
    )

    def to_record(self) -> TaskCallbackRecord:
        return TaskCallbackRecord(
            id=self.id,
            invoker=self.invoker,
            run_id=self.run_id,
            node_id=self.node_id,
            main_session_id=self.main_session_id,
            status=self.status,
            orig_callback_data=self.orig_callback_data,
            execution_graph=_loads(self.execution_graph),
            result=_loads(self.result),
            result_success=self.result_success,
            exec_error=self.exec_error,
            extend_props=_loads(self.extend_props),
            event_id=self.event_id,
            process_status=self.process_status,
            processed_at=self.processed_at,
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskActionLogModel(Base):
    """Append-only high-volume node action history."""

    __tablename__ = "task_action_log"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    event_id = Column(String(256), nullable=False)
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)
    seq = Column(Integer, nullable=False)
    action = Column(String(64), nullable=False)
    loop_round = Column(Integer, nullable=True)
    attempt = Column(Integer, nullable=False, default=0)
    status_from = Column(String(64), nullable=True)
    status_to = Column(String(64), nullable=True)
    payload = Column(Text, nullable=False)
    instance_id = Column(String(256), nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modified = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_task_action_event", "event_id", unique=True),
        Index("uk_task_node_action_seq", "task_id", "node_id", "seq", unique=True),
        Index("idx_task_action_task_node", "task_id", "node_id", "seq"),
        Index("idx_task_action_created", "gmt_create"),
    )


class TaskTrajectoryModel(Base):
    """ORM for ``task_trajectory`` — one head row per task (UPSERT on assemble,
    UPDATE on analysis backfill).

    Independent trajectory entity: NO foreign key / NO association column to
    ``task_action_log`` or ``task_callback`` (spec invariant). ``gmt_create`` /
    ``gmt_modified`` are real stored columns (spec decision #7). For the head
    row, ``TaskTrajectoryRepository.upsert_head`` does NOT supply
    ``gmt_create``/``gmt_modified`` on insert and relies on the DB
    ``func.now()`` default (the head is not timeline-ordered); only the
    event-row path (``insert_event`` on ``TaskTrajectoryEventModel``) supplies
    ``gmt_create`` from the domain int-ms timestamp for timeline ordering.
    ``backfill_analysis`` sets ``gmt_modified`` explicitly in its UPDATE dict.
    """

    __tablename__ = "task_trajectory"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    task_id = Column(_TASK_ID, nullable=False)
    analysis = Column(Text, nullable=True)
    # gmt_create 由 repo 从 domain int(ms) 转换写入,不依赖 DB DEFAULT。
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    # SQLAlchemy bridge: real DB column is `gmt_modify` (NOT gmt_modified).
    # task_trajectory was provisioned from an earlier DDL where the audit
    # column was named `gmt_modify`; a later rename to the repo-wide
    # `gmt_modified` convention touched ORM + DDL, but CREATE TABLE IF NOT
    # EXISTS never ALTERs an existing table, so the deployed column stayed
    # `gmt_modify`. The Python attribute name stays `gmt_modified` to keep
    # record/to_record/caller code convention-aligned; only the SQL column
    # name is overridden here. Drop this override once ALTER rename lands.
    gmt_modified = Column(
        "gmt_modify", DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uk_task_trajectory_task", "task_id", unique=True),
    )

    def to_record(self) -> TaskTrajectoryRecord:
        return TaskTrajectoryRecord(
            id=self.id,
            task_id=self.task_id,
            analysis=self.analysis,
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskTrajectoryEventModel(Base):
    """ORM for ``task_trajectory_events`` — append-only event projection rows
    (one row per gate emission; no unique constraint, duplicates accepted).

    Independent trajectory entity: NO foreign key / NO association column to
    ``task_action_log`` or ``task_callback`` (spec invariant). ``action_input``
    / ``boost_reason`` / ``ext_info`` / ``analysis`` are TEXT (raw strings — ``action_input`` is a
    digest/原文, ``boost_reason`` is the free-text 任务推进理由, ``ext_info`` is free JSON the domain does not map, ``analysis``
    is an embedded JSON string). ``gmt_create`` = event emission time (timeline
    ordering key); the repo (P1b) ALWAYS supplies it from the domain int-ms
    timestamp and does NOT rely on the DB ``DEFAULT CURRENT_TIMESTAMP`` (kept
    only as a fallback). The repo ``list_events_by_task`` MUST ``ORDER BY
    gmt_create ASC, id ASC`` for deterministic same-second timeline ordering.
    """

    __tablename__ = "task_trajectory_events"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)
    action_type = Column(String(64), nullable=False)
    action_input = Column(Text, nullable=True)
    action_result = Column(Text, nullable=True)
    status_from = Column(String(64), nullable=True)
    status_to = Column(String(64), nullable=True)
    attempt = Column(Integer, nullable=False, default=0)
    boost_reason = Column(Text, nullable=True)
    error_type = Column(String(64), nullable=True)
    error_msg = Column(Text, nullable=True)
    ext_info = Column(Text, nullable=True)
    analysis = Column(Text, nullable=True)
    # gmt_create 由 repo 从 domain int(ms) 转换写入,不依赖 DB DEFAULT。
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    # SQLAlchemy bridge: real DB column is `gmt_modify` (NOT gmt_modified).
    # task_trajectory_events was provisioned under `gmt_modify` (pre-rename
    # DDL); the ORM/DDL were later renamed to `gmt_modified` but CREATE TABLE
    # IF NOT EXISTS never altered the deployed table, so its column is still
    # `gmt_modify` and SELECT/UPDATE of `gmt_modified` raised MySQL 1054.
    # Attribute name stays `gmt_modified` (keeps record/to_record/callers
    # aligned); only the SQL column name is overridden. Drop the override
    # once `ALTER TABLE ... CHANGE COLUMN gmt_modify gmt_modified ...` lands.
    gmt_modified = Column(
        "gmt_modify", DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("idx_task_trajectory_events_task", "task_id", "gmt_create"),
        Index("idx_task_trajectory_events_node", "task_id", "node_id", "gmt_create"),
    )

    def to_record(self) -> TrajectoryEventRecord:
        return TrajectoryEventRecord(
            id=self.id,
            task_id=self.task_id,
            node_id=self.node_id,
            action_type=self.action_type,
            action_input=self.action_input,
            action_result=self.action_result,
            status_from=self.status_from,
            status_to=self.status_to,
            attempt=self.attempt,
            boost_reason=self.boost_reason,
            error_type=self.error_type,
            error_msg=self.error_msg,
            ext_info=self.ext_info,
            analysis=self.analysis,
            gmt_create=self.gmt_create,
            gmt_modified=self.gmt_modified,
        )


class TaskCallbackCorrelationModel(Base):
    """ORM for ``task_callback_correlation`` (REQ-P1) — persists the
    callback↔(task, node, retry) correlation so in-flight callbacks arriving
    after an instance restart can be re-attached to the right node by
    ``event_id`` (idempotent).

    Mirrors ``task_callback`` idiom (TaskCallbackModel): ``event_id`` plain
    ``String(256)`` for its unique key (matching task_callback.event_id), and
    ``_SESSION_ID`` / ``_TASK_ID`` / ``_NODE_ID`` binary-string helpers for the
    identifier columns. ``gmt_create`` is the only timestamp (no gmt_modified —
    this is an append-only correlation row);
    ``TaskCallbackCorrelationRepository.upsert_on_register`` does NOT supply
    ``gmt_create`` on insert and relies on the DB ``func.now()`` default (the
    correlation table is a lookup keyed by ``event_id``, not a
    timeline-ordered one).
    """

    __tablename__ = "task_callback_correlation"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    event_id = Column(String(256), nullable=False)
    main_session_id = Column(_SESSION_ID, nullable=False)
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=False)
    retry = Column(Integer, nullable=False, default=0)
    # gmt_create 由 repo 从 domain int(ms) 转换写入,不依赖 DB DEFAULT。
    gmt_create = Column(DateTime, default=func.now(), nullable=False)

    __table_args__ = (
        Index("uk_task_callback_correlation_event", "event_id", unique=True),
        Index("idx_task_callback_correlation_node", "task_id", "node_id"),
    )

    def to_record(self) -> TaskCallbackCorrelationRecord:
        return TaskCallbackCorrelationRecord(
            id=self.id,
            event_id=self.event_id,
            main_session_id=self.main_session_id,
            task_id=self.task_id,
            node_id=self.node_id,
            retry=self.retry,
            gmt_create=self.gmt_create,
        )


class TaskArtifactModel(Base):
    """ORM for ``task_artifact`` — append-only immutable artifact manifest rows
    (spec 2026-10-20-task-artifact-domain, one row per published artifact).

    Written ONLY inside the ``save_graph`` transaction (inline write, same
    ``TaskCallbackModel`` precedent) and read via ``TaskArtifactRepositoryProtocol``;
    no repository offers an UPDATE path. ``content`` is kind-tagged canonical JSON
    (parsed into the domain branch object on ``to_record``). ``storage`` is a
    derived-consistency column: ``inline`` for non-file branches, the
    ``FileContent.storage_type`` value for the file branch (enforced by the domain
    constructors). ``gmt_create`` is ALWAYS supplied by the repo from the domain
    int-ms ``created_at`` (DB DEFAULT kept only as a fallback, trajectory
    precedent) and folded back to ``created_at`` on read. Unlike the trajectory
    tables' historical drift, the Python attribute name here IS ``gmt_modify``
    — matching the DDL column from day one.
    """

    __tablename__ = "task_artifact"

    id = Column(
        AutoIncrementBigInteger, primary_key=True, autoincrement=True, nullable=False
    )
    artifact_id = Column(_binary_string(32), nullable=False)
    artifact_name = Column(String(255), nullable=True)
    task_id = Column(_TASK_ID, nullable=False)
    node_id = Column(_NODE_ID, nullable=True)  # 发布路径必填;NULL 仅为容错/人工修数留口
    attempt = Column(Integer, nullable=True)
    scope_session_id = Column(_binary_string(512), nullable=True)
    kind = Column(String(64), nullable=False)
    storage = Column(String(2048), nullable=True)
    content = Column(
        Text().with_variant(mysql.MEDIUMTEXT(), "mysql"), nullable=False
    )
    content_hash = Column(String(64), nullable=True)
    creator = Column(String(128), nullable=True)
    modifier = Column(String(128), nullable=True)
    gmt_create = Column(DateTime, default=func.now(), nullable=False)
    gmt_modify = Column(
        DateTime, default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("idx_dedupe", "task_id", "node_id", "attempt", "kind", "content_hash"),
        Index("idx_artifact_id", "artifact_id"),
        Index("idx_scope_session", "scope_session_id", "gmt_create"),
        Index("idx_task_kind", "task_id", "kind", "gmt_create"),
        Index("idx_task_name", "task_id", "artifact_name"),
    )

    def to_record(self) -> TaskArtifactRecord:
        return TaskArtifactRecord(
            artifact_id=self.artifact_id,
            artifact_name=self.artifact_name,
            task_id=self.task_id,
            node_id=self.node_id,
            attempt=self.attempt,
            scope_session_id=self.scope_session_id,
            kind=self.kind,
            storage=self.storage,
            content=content_from_json(self.content),
            content_hash=self.content_hash,
            creator=self.creator,
            modifier=self.modifier,
            created_at=(
                int(self.gmt_create.timestamp() * 1000) if self.gmt_create else 0
            ),
            gmt_create=self.gmt_create,
        )
