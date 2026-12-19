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


class ContextCollabVersionConflict(Conflict):
    """Context collab 写入与当前聚合版本/状态冲突。"""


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
