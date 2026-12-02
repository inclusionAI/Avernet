"""Table-faithful record dataclasses + projection helpers for the 5 task tables.

Mirrors ``core/task_queue/types.py``: frozen dataclasses returned by repositories
(never ORM objects). Structured TEXT columns hold parsed JSON (``dict``) or raw
``str``; enum columns hold the domain enum. Projections onto domain dataclasses
are provided where the mapping needs no nested (de)serialization (``Relation``,
``AcceptanceResult``). ``TaskSpec``/``TaskInfo``/``RuntimeInfo`` projections are
deferred — the domain dataclasses have no (de)serialization and the full graph
state has no persistence home yet (spec §3); the records hold parsed dicts so the
projection can be added later without a schema change.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from agentclaw.community.core.task.domain.models import (
    AcceptanceResult,
    AcceptanceVerdict,
    NodeAction,
    NodeActionEvent,
    Relation,
    RelationType,
    Status,
)
from agentclaw.community.core.task.task_context.task_artifact import ArtifactContent
from agentclaw.community.utils.app_utils import get_current_executor_app
from agentclaw.community.utils.env_utils import get_current_env


@dataclass(frozen=True)
class TaskInfoRecord:
    id: int
    task_id: str
    source_type: str
    owner_user_id: str
    owner_bot_id: str
    execution_config: Optional[dict[str, Any]]
    task_spec: dict[str, Any]
    status: Status
    intake_session_id: Optional[str] = None
    # Read-side owner display fields. They are enriched from authoritative
    # Bot/staff services and are not persisted in task_info.
    owner_bot_name: Optional[str] = None
    owner_user_name: Optional[str] = None
    # Immutable creation anchor (ac_bots.entity_id) of the owner bot, enriched
    # alongside owner_bot_name. None means the bot row could not be resolved —
    # never fabricate it from owner_id (owner may have been handed off).
    owner_bot_entity_id: Optional[str] = None
    graph_run_id: Optional[str] = None
    graph_loop_round: int = 0
    graph_output: Optional[dict[str, Any]] = None
    graph_extend_props: Optional[dict[str, Any]] = None
    graph_version: int = 0
    lease_owner: Optional[str] = None
    harness_owner: Optional[str] = None
    lease_until: Optional[int] = None
    heartbeat_at: Optional[int] = None
    env: str = field(default_factory=get_current_env)
    executor_app: str = field(default_factory=get_current_executor_app)
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None


@dataclass(frozen=True)
class TaskNodeSessionRef:
    """Read-side reference from a chat session to one visible task node."""

    task_id: str
    node_id: str
    owner_user_id: str
    # Legacy rows created before timestamps were projected may not carry this.
    updated_at: datetime | None = None


@dataclass(frozen=True)
class TaskNodeRecord:
    id: int
    task_id: str
    node_id: str
    task_spec: dict[str, Any]
    status: Status
    is_deleted: bool = False
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None


@dataclass(frozen=True)
class TaskNodeRunInfoRecord:
    id: int
    node_id: str
    task_id: str
    run_mode: Optional[str]
    assignee: Optional[str]
    output: Optional[dict[str, Any]]
    acceptance_result: Optional[dict[str, Any]]
    retry: int
    session_id: Optional[str]
    extend_props: Optional[dict[str, Any]]
    start_time: Optional[int]
    update_time: Optional[int]
    end_time: Optional[int]
    actual_goal: Optional[dict[str, Any]] = None
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None

    def to_acceptance_result(self) -> Optional[AcceptanceResult]:
        """Project the ``acceptance_result`` JSON dict onto the domain type."""
        if self.acceptance_result is None:
            return None
        raw = self.acceptance_result
        done_items = (
            list(raw["done_items"])
            if "done_items" in raw
            else [
                item
                for item in raw.get("acceptances_metric", [])
                if not (isinstance(item, dict) and item.get("passed") is False)
            ]
        )
        gap_items = (
            list(raw["gap_items"])
            if "gap_items" in raw
            else list(raw.get("gaps", []))
        )
        return AcceptanceResult(
            verdict=AcceptanceVerdict(raw["verdict"]),
            done_items=done_items,
            gap_items=gap_items,
        )


@dataclass(frozen=True)
class BbsTaskRolloutRecord:
    """BBS 任务同一节点下的一次执行尝试（run_info 行），供前端多版本时间展示。

    ``rollout_id`` 取 ``task_node_run_info.id``（稳定且全局唯一）；``retry`` 为原始重试序号。
    仅做只读投影，不引入新的版本/调度语义。
    """

    rollout_id: int
    retry: int
    name: str
    status: str
    begin_time: Optional[datetime]
    end_time: Optional[datetime]
    assignee_name: Optional[str] = None
    result_summary: Optional[str] = None


@dataclass(frozen=True)
class BbsTaskOverviewRecord:
    """``GET /bbs/list`` 后端联合投影:`task_node_run_info` (run_mode='bbs') ⋈ `task_node`,
    再按 task_id 补 `task_info.owner_bot_id`(publisher)。忠实映射给定 SQL 的列别名。

    `task_spec`/`extend_props`/`acceptance_result` 为已 JSON 解析的原始 dict;title/goal/
    acceptances/assignee_name 由 adapter translator 二次解析(不在此 record 内)。
    """

    task_id: str
    node_id: str
    run_mode: Optional[str]
    retry: int
    assignee_id: Optional[str]  # task_node_run_info.assignee(原 SQL 别名 assignee_id)
    status: Status  # task_node.status(领域枚举)
    acceptance_result: Optional[dict[str, Any]]
    extend_props: Optional[dict[str, Any]]
    relay_create_time: Optional[datetime]  # task_node.gmt_create
    relay_begin_time: Optional[datetime]  # task_node_run_info.gmt_create
    relay_end_time: Optional[datetime]  # task_node_run_info.gmt_modified
    task_spec: dict[str, Any]
    publisher: Optional[str]  # task_info.owner_bot_id(缺失 → None)
    owner_user_id: Optional[str] = None  # task_info.owner_user_id;供 service 批量查 name(不进 DTO)
    publisher_name: Optional[str] = None  # 发布方 bot 名称(service enrich;缺失/降级 → None)
    rollouts: list[BbsTaskRolloutRecord] = field(default_factory=list)


@dataclass
class TaskNodeRunInfoUpdate:
    """Partial update for ``task_node_run_info``. ``None`` means leave the row
    unchanged (mirrors the domain ``TaskNodePatch``/``TaskGraphPatch`` idiom)."""

    run_mode: Optional[str] = None
    assignee: Optional[str] = None
    output: Optional[dict[str, Any]] = None
    acceptance_result: Optional[dict[str, Any]] = None
    session_id: Optional[str] = None
    extend_props: Optional[dict[str, Any]] = None
    start_time: Optional[int] = None
    update_time: Optional[int] = None
    end_time: Optional[int] = None


@dataclass(frozen=True)
class TaskNodeRelationRecord:
    id: int
    task_id: str
    src_node_id: str
    dst_node_id: str
    relation_type: RelationType
    extend_props: Optional[dict[str, Any]]
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None

    def to_relation(self) -> Relation:
        """Clean 1:1 projection onto domain ``Relation``."""
        return Relation(
            src_id=self.src_node_id,
            dst_id=self.dst_node_id,
            type=self.relation_type,
            extend_props=dict(self.extend_props) if self.extend_props else {},
        )


@dataclass(frozen=True)
class TaskCallbackRecord:
    id: int
    invoker: str
    run_id: str
    node_id: str
    main_session_id: str
    status: Optional[str]
    orig_callback_data: str
    execution_graph: Optional[dict[str, Any]]
    result: Optional[dict[str, Any]]
    result_success: Optional[bool]
    exec_error: Optional[str]
    extend_props: Optional[dict[str, Any]]
    event_id: Optional[str] = None
    process_status: Optional[str] = None
    processed_at: Optional[datetime] = None
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None


@dataclass(frozen=True)
class TaskActionLogRecord:
    """Table-faithful record for one append-only node action."""

    id: int
    event_id: str
    task_id: str
    node_id: str
    seq: int
    action: NodeAction
    loop_round: Optional[int]
    attempt: int
    status_from: Optional[Status]
    status_to: Optional[Status]
    payload: dict[str, Any]
    instance_id: Optional[str]
    gmt_create: Optional[datetime] = None

    def to_event(self) -> NodeActionEvent:
        return NodeActionEvent(
            seq=self.seq,
            ts=int(self.gmt_create.timestamp() * 1000) if self.gmt_create else 0,
            action=self.action,
            loop_round=self.loop_round or 0,
            attempt=self.attempt,
            status_from=self.status_from,
            status_to=self.status_to,
            payload=dict(self.payload),
        )


# ---------------------------------------------------------------------------
# Task trajectory storage records (REQ-11 + REQ-P1).
#
# Table-faithful records for the trajectory旁路采集 tables. ``action_input`` /
# ``ext_info`` / ``analysis`` are kept as the raw stored strings: ``action_input``
# is a digest/原文 (not JSON); ``ext_info`` is free JSON the domain object does
# NOT map (analyzer reads on demand, spec REQ-1); ``analysis`` is an embedded
# ``TrajectoryAnalysis`` JSON string. Repo (P1b) supplies ``gmt_create`` from the
# domain int-ms timestamp and does NOT rely on the DB ``DEFAULT CURRENT_TIMESTAMP``
# (kept only as a fallback). No FK / no association to ``task_action_log`` or
# ``task_callback`` — independent trajectory entity (spec invariant).
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrajectoryEventRecord:
    """Table-faithful record for one ``task_trajectory_events`` row (append-only)."""

    id: int
    task_id: str
    node_id: str
    action_type: str
    attempt: int
    action_result: Optional[str] = None
    action_input: Optional[str] = None
    status_from: Optional[str] = None
    status_to: Optional[str] = None
    boost_reason: Optional[str] = None
    error_type: Optional[str] = None
    error_msg: Optional[str] = None
    ext_info: Optional[str] = None
    analysis: Optional[str] = None
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None


@dataclass(frozen=True)
class TaskTrajectoryRecord:
    """Table-faithful record for one ``task_trajectory`` head row (per task)."""

    id: int
    task_id: str
    analysis: Optional[str] = None
    gmt_create: Optional[datetime] = None
    gmt_modified: Optional[datetime] = None


@dataclass(frozen=True)
class TaskCallbackCorrelationRecord:
    """Table-faithful record for one ``task_callback_correlation`` row (REQ-P1).

    Persists the callback↔(node, retry) correlation across restarts so in-flight
    callbacks arriving after a restart can be re-attached to the right node.
    """

    id: int
    event_id: str
    main_session_id: str
    task_id: str
    node_id: str
    retry: int
    gmt_create: Optional[datetime] = None


@dataclass(frozen=True)
class TaskArtifactRecord:
    """Table-faithful record for one ``task_artifact`` row(spec 2026-10-20-task-artifact-domain §6)。

    append-only 不可变清单:无任何 UPDATE 投影;``content`` 存解析后的领域分支对象,
    ``created_at``(int ms)读时由 ``gmt_create`` 折算(trajectory 同款惯例)。可空列
    (``node_id``/``attempt``/``content_hash``/``creator``/``modifier`` 等)为容错/人工修数
    留口,发布路径必填由领域侧保证。
    """

    artifact_id: str
    artifact_name: Optional[str]
    task_id: str
    node_id: Optional[str]
    attempt: Optional[int]
    scope_session_id: Optional[str]
    kind: str
    storage: str
    content: ArtifactContent
    content_hash: Optional[str]
    creator: Optional[str]
    modifier: Optional[str]
    created_at: int
    gmt_create: Optional[datetime] = None
