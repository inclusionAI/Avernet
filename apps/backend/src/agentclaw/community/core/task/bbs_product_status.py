"""BBS 代办任务产品状态模型(只读投影)。

把执行框架的运行时节点状态(``Status`` 8 态)投影为产品面向的 12 态协作状态,
并给出状态分组、终态判定与合法转移动作。本模块只服务于读取侧:

- 不写库、不驱动任务状态机;
- 不新增调度/审批/通知机制;
- 未识别的运行时状态返回 ``None``,由调用方保持既有降级策略(不入列),不伪造完成。

状态全集来自需求文档《代办任务协作形态——状态重新设计需求文档》§3.1:

活跃态: OPEN / ASSIGNED / IN_PROGRESS / WAITING / BLOCKED / IN_REVIEW
暂停态: SUSPENDED / DEFERRED
终态:   COMPLETED / REJECTED / CANCELLED / DUPLICATE

``REJECTED`` 按需求归入终态分组展示,但允许 ``resubmit`` 返工回 ``IN_PROGRESS``;
因此 ``is_terminal`` 只表示"当前不可继续推进",不表示"永不可重开"。

显式扩展位(供后续写入侧/存量数据标注,本阶段不产生写入;硬终态 SUCCESS/CANCELLED
始终以运行时状态为准,不被陈旧标记改写):

- ``extend_props["bbs_product_status"]``: 12 态之一,优先于运行时映射;
- ``extend_props["bbs_duplicate_of"]``: 非空 → DUPLICATE;
- ``extend_props["bbs_defer_until"]``: 非空 → DEFERRED;
- ``extend_props["bbs_suspended"]``: 真值 → SUSPENDED;
- ``extend_props["bbs_wait_target"]`` / ``bbs_waiting_reason``: 非空 → WAITING;
- ``extend_props["bbs_block_reason"]``: 非空 → BLOCKED。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping


class BbsProductStatus(StrEnum):
    """产品面向的 BBS 任务状态(12 态)。"""

    OPEN = "OPEN"  # 待认领
    ASSIGNED = "ASSIGNED"  # 已分配/待开始
    IN_PROGRESS = "IN_PROGRESS"  # 进行中
    WAITING = "WAITING"  # 等待中(等外部输入/依赖)
    BLOCKED = "BLOCKED"  # 已阻塞
    IN_REVIEW = "IN_REVIEW"  # 审核中/待验收
    SUSPENDED = "SUSPENDED"  # 已挂起
    DEFERRED = "DEFERRED"  # 已延期
    COMPLETED = "COMPLETED"  # 已完成
    REJECTED = "REJECTED"  # 已驳回,可返工
    CANCELLED = "CANCELLED"  # 已取消
    DUPLICATE = "DUPLICATE"  # 重复关闭


class BbsStatusGroup(StrEnum):
    """状态展示分组:活跃 / 暂停 / 终态。"""

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    TERMINAL = "TERMINAL"


class BbsTaskAction(StrEnum):
    """状态转移动作标识(与需求文档 §3.3 对齐)。"""

    ASSIGN = "assign"
    CLAIM = "claim"
    START = "start"
    SUBMIT_REVIEW = "submit_review"
    APPROVE = "approve"
    REJECT = "reject"
    RESUBMIT = "resubmit"
    MARK_WAITING = "mark_waiting"
    RESOLVE_WAITING = "resolve_waiting"
    MARK_BLOCKED = "mark_blocked"
    RESOLVE_BLOCKED = "resolve_blocked"
    COMPLETE = "complete"
    SUSPEND = "suspend"
    RESUME = "resume"
    DEFER = "defer"
    CANCEL = "cancel"
    MARK_DUPLICATE = "mark_duplicate"


_STATUS_GROUP: dict[BbsProductStatus, BbsStatusGroup] = {
    BbsProductStatus.OPEN: BbsStatusGroup.ACTIVE,
    BbsProductStatus.ASSIGNED: BbsStatusGroup.ACTIVE,
    BbsProductStatus.IN_PROGRESS: BbsStatusGroup.ACTIVE,
    BbsProductStatus.WAITING: BbsStatusGroup.ACTIVE,
    BbsProductStatus.BLOCKED: BbsStatusGroup.ACTIVE,
    BbsProductStatus.IN_REVIEW: BbsStatusGroup.ACTIVE,
    BbsProductStatus.SUSPENDED: BbsStatusGroup.SUSPENDED,
    BbsProductStatus.DEFERRED: BbsStatusGroup.SUSPENDED,
    BbsProductStatus.COMPLETED: BbsStatusGroup.TERMINAL,
    BbsProductStatus.REJECTED: BbsStatusGroup.TERMINAL,
    BbsProductStatus.CANCELLED: BbsStatusGroup.TERMINAL,
    BbsProductStatus.DUPLICATE: BbsStatusGroup.TERMINAL,
}

# 源状态 -> {动作: 目标状态}。只登记需求明确的合法转移;未登记即非法。
_TRANSITIONS: dict[BbsProductStatus, dict[BbsTaskAction, BbsProductStatus]] = {
    BbsProductStatus.OPEN: {
        BbsTaskAction.ASSIGN: BbsProductStatus.ASSIGNED,
        BbsTaskAction.CLAIM: BbsProductStatus.ASSIGNED,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.ASSIGNED: {
        BbsTaskAction.START: BbsProductStatus.IN_PROGRESS,
        BbsTaskAction.DEFER: BbsProductStatus.DEFERRED,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.IN_PROGRESS: {
        BbsTaskAction.SUBMIT_REVIEW: BbsProductStatus.IN_REVIEW,
        BbsTaskAction.COMPLETE: BbsProductStatus.COMPLETED,
        BbsTaskAction.MARK_WAITING: BbsProductStatus.WAITING,
        BbsTaskAction.MARK_BLOCKED: BbsProductStatus.BLOCKED,
        BbsTaskAction.SUSPEND: BbsProductStatus.SUSPENDED,
        BbsTaskAction.DEFER: BbsProductStatus.DEFERRED,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.WAITING: {
        BbsTaskAction.RESOLVE_WAITING: BbsProductStatus.IN_PROGRESS,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.BLOCKED: {
        BbsTaskAction.RESOLVE_BLOCKED: BbsProductStatus.IN_PROGRESS,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.IN_REVIEW: {
        BbsTaskAction.APPROVE: BbsProductStatus.COMPLETED,
        BbsTaskAction.REJECT: BbsProductStatus.REJECTED,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.SUSPENDED: {
        BbsTaskAction.RESUME: BbsProductStatus.IN_PROGRESS,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.DEFERRED: {
        BbsTaskAction.RESUME: BbsProductStatus.ASSIGNED,
        BbsTaskAction.CANCEL: BbsProductStatus.CANCELLED,
        BbsTaskAction.MARK_DUPLICATE: BbsProductStatus.DUPLICATE,
    },
    BbsProductStatus.REJECTED: {
        BbsTaskAction.RESUBMIT: BbsProductStatus.IN_PROGRESS,
    },
    BbsProductStatus.COMPLETED: {},
    BbsProductStatus.CANCELLED: {},
    BbsProductStatus.DUPLICATE: {},
}


@dataclass(frozen=True)
class BbsProductStatusProjection:
    """一次只读投影的结果。"""

    status: BbsProductStatus
    group: BbsStatusGroup
    is_terminal: bool
    allowed_actions: tuple[BbsTaskAction, ...]
    #: ``explicit`` = 由 extend_props 显式标注;``runtime`` = 由运行时状态推导。
    source: str


def _normalize(value: Any) -> str:
    if value is None:
        return ""
    return str(getattr(value, "value", value)).strip().upper()


def _truthy(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def resolve_explicit_product_status(
    extend_props: Mapping[str, Any] | None,
) -> BbsProductStatus | None:
    """读取 ``extend_props`` 中的显式产品状态标注;无有效标注返回 ``None``。"""
    if not extend_props:
        return None
    raw = _normalize(extend_props.get("bbs_product_status"))
    if raw:
        try:
            return BbsProductStatus(raw)
        except ValueError:
            return None
    if _truthy(extend_props.get("bbs_duplicate_of")):
        return BbsProductStatus.DUPLICATE
    if _truthy(extend_props.get("bbs_defer_until")):
        return BbsProductStatus.DEFERRED
    if _truthy(extend_props.get("bbs_suspended")):
        return BbsProductStatus.SUSPENDED
    if _truthy(extend_props.get("bbs_wait_target")) or _truthy(
        extend_props.get("bbs_waiting_reason")
    ):
        return BbsProductStatus.WAITING
    if _truthy(extend_props.get("bbs_block_reason")):
        return BbsProductStatus.BLOCKED
    return None


def _runtime_status_to_product_status(
    node_status: Any,
    acceptance_result: Mapping[str, Any] | None,
) -> BbsProductStatus | None:
    runtime = _normalize(node_status)
    if not runtime:
        return None
    if runtime == "PENDING":
        # 已发布待认领;HUNG(回收待重接)在 BBS 语义下同样回到待认领池。
        return BbsProductStatus.OPEN
    if runtime == "PLANNING":
        # 已被承接,进入规划/分解;对广场读者等价于"已分配,尚未执行"。
        return BbsProductStatus.ASSIGNED
    if runtime == "RUNNING":
        return BbsProductStatus.IN_PROGRESS
    if runtime == "DONE":
        return BbsProductStatus.IN_REVIEW
    if runtime == "SUCCESS":
        return BbsProductStatus.COMPLETED
    if runtime == "FAILED":
        verdict = _normalize((acceptance_result or {}).get("verdict"))
        if verdict in {"FAILED", "FAIL"}:
            return BbsProductStatus.REJECTED
        return BbsProductStatus.BLOCKED
    if runtime == "HUNG":
        return BbsProductStatus.OPEN
    if runtime == "CANCELLED":
        return BbsProductStatus.CANCELLED
    return None


def status_group(status: BbsProductStatus) -> BbsStatusGroup:
    return _STATUS_GROUP[status]


def is_terminal(status: BbsProductStatus) -> bool:
    return _STATUS_GROUP[status] is BbsStatusGroup.TERMINAL


def allowed_actions(status: BbsProductStatus) -> tuple[BbsTaskAction, ...]:
    return tuple(_TRANSITIONS.get(status, {}).keys())


def transition_target(
    status: BbsProductStatus, action: BbsTaskAction | str
) -> BbsProductStatus | None:
    """合法转移返回目标状态;非法转移返回 ``None``(调用方据此拒绝)。"""
    try:
        normalized_action = (
            action
            if isinstance(action, BbsTaskAction)
            else BbsTaskAction(str(action).strip().lower())
        )
    except ValueError:
        return None
    return _TRANSITIONS.get(status, {}).get(normalized_action)


def project_bbs_product_status(
    node_status: Any,
    extend_props: Mapping[str, Any] | None = None,
    acceptance_result: Mapping[str, Any] | None = None,
) -> BbsProductStatusProjection | None:
    """把一条 BBS 节点投影为产品状态;未知运行时状态返回 ``None``。

    非硬终态时显式标注优先于运行时推导:后续写入侧或存量数据可用
    ``bbs_product_status`` 表达 WAITING/SUSPENDED/DEFERRED/DUPLICATE 等
    运行时枚举未覆盖的协作状态;运行时 SUCCESS/CANCELLED 为硬终态,优先保留。
    """
    derived = _runtime_status_to_product_status(node_status, acceptance_result)
    # 硬终态(已完成/已取消)不可被陈旧的扩展标记改写成活跃态;终态显式标注本身也合法。
    if derived in {BbsProductStatus.COMPLETED, BbsProductStatus.CANCELLED}:
        return _projection(derived, source="runtime")
    explicit = resolve_explicit_product_status(extend_props)
    if explicit is not None:
        return _projection(explicit, source="explicit")
    if derived is None:
        return None
    return _projection(derived, source="runtime")


def _projection(
    status: BbsProductStatus, *, source: str
) -> BbsProductStatusProjection:
    return BbsProductStatusProjection(
        status=status,
        group=status_group(status),
        is_terminal=is_terminal(status),
        allowed_actions=allowed_actions(status),
        source=source,
    )
