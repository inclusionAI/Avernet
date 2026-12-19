"""Context collaboration 领域错误类型(BBS context collab 各任务共享)。

继承 ``agentclaw.community.core.errors`` 的语义错误层级,不携带任何
HTTP/传输层信息;状态码映射由 adapter 层完成。
"""

from __future__ import annotations

from enum import Enum

from agentclaw.community.core.errors import (
    Conflict,
    InternalError,
    NotFound,
    ValidationError,
)


class ContextCollabValidationError(ValidationError):
    """Context collab 输入校验失败(缺字段、空值、未知枚举 wire 值等)。"""


class ContextCollabNotFoundError(NotFound):
    """Context collab 目标聚合或事件不存在。"""


VERSION_CONFLICT_REASON = "revision_conflict"
# ``ContextCollabVersionConflict`` 在公开 409 响应的 ``data.reason`` 中发布的
# 可观测判别小闭集(executor 与调用方据此选择重试/停止/通知调度,不依赖任何
# 报错文案)。新增取值必须同步 stage handoff 指引与 ``l5_methods/README.md``。
VERSION_CONFLICT_REASONS = frozenset(
    {
        # 并发 CAS 冲突(replication/running 写入或未分类状态冲突):按
        # MULTI-ROLLOUT 重试契约用同一请求重试。
        "revision_conflict",
        # 本 Stage 已停止/历史/终态:不要为终态分配再报新事实。
        "terminal_stage",
        # 多源 controller 已终态:不要为终态控制器再报新事实。
        "terminal_controller",
        # 候选已历史/撤销或超出当前世代:不要为此候选再报新事实。
        "historical_candidate",
        # RUN_FAILED 落在没有运行分配的 Stage 上:告知调度侧,不盲目重试。
        "allocation_missing",
    }
)


class ContextCollabVersionConflict(Conflict):
    """Context collab 写入与当前聚合版本/状态冲突。

    ``reason`` 是公开 409 响应 ``data.reason`` 的取值来源,不是日志字符串。
    默认 ``revision_conflict``:未显式分类的既有 CAS/状态冲突一律按可重试
    对待——错类重试只会被同样的 409 幂等拒绝,错误弃报才会丢失已完成的上报。

    子类可在 ``super().__init__`` 之前预置 ``self.reason``(如任务桥的
    ``ContextCollabTaskConflict`` 预置 ``TaskRejectionReason`` 枚举并公开
    ``.value``):未显式传 ``reason`` 时必须保留子类预置值,绝不能回退到
    默认值覆盖。
    """

    def __init__(self, message: str, *, reason: str | None = None) -> None:
        if reason is None and "reason" in self.__dict__:
            # A subclass preset self.reason before super().__init__ (the dev
            # enum-reason task conflicts publish ``.value`` in the 409 body);
            # re-defaulting here would clobber that contract with a plain str
            # and turn those 409s into AttributeErrors.
            super().__init__(message)
            return
        if reason is None:
            reason = VERSION_CONFLICT_REASON
        if reason not in VERSION_CONFLICT_REASONS:
            raise ValueError(f"unknown version conflict reason: {reason!r}")
        self.reason = reason
        super().__init__(message)


class ContextCollabParentEventError(ValidationError):
    """事件 DAG 因果校验失败(parent_event 不存在或非法)。"""


class ProductInstantiationIncompleteError(InternalError):
    """L4 creation committed but product/Method initialization did not complete.

    expected_version is the newly created Collet revision, not necessarily its
    current revision after a partial binding. Inspect persisted state before
    retrying selection or recovering Method bindings; do not create again.
    """

    def __init__(self, collet_id: str, expected_version: int) -> None:
        self.collet_id = collet_id
        self.expected_version = expected_version
        super().__init__(
            f"product instantiation incomplete for Collet {collet_id!r}; "
            "inspect selection and recover on this Collet instead of creating again"
        )


class TaskRejectionReason(str, Enum):
    """Payload-free task-bridge diagnostics; never constructed from input prose."""

    INVALID_ARTIFACT_ID = "invalid_artifact_id"
    INVALID_FINISH_EVIDENCE = "invalid_finish_evidence"
    ARTIFACT_NOT_FOUND = "artifact_not_found"
    ARTIFACT_NOT_IN_FINISH_SCOPE = "artifact_not_in_finish_scope"
    ARTIFACT_NOT_IN_TASK_SCOPE = "artifact_not_in_task_scope"
    RELAY_DECISION_REQUIRED = "relay_decision_required"
    EXECUTION_ALREADY_TERMINAL = "execution_already_terminal"


class ContextCollabTaskValidationError(ContextCollabValidationError):
    def __init__(self, reason: TaskRejectionReason) -> None:
        self.reason = reason
        self.collab_reason = reason.value
        super().__init__(reason.value)


class ContextCollabTaskConflict(ContextCollabVersionConflict):
    def __init__(self, reason: TaskRejectionReason) -> None:
        self.reason = reason
        self.collab_reason = reason.value
        super().__init__(reason.value)
