"""Fail-closed shutdown consent from the current authenticated human feedback."""

import re

from ..errors import ContextCollabValidationError as Invalid
from ..l4_context_primitives.product_status import AdjustTypeEnum as A
from .multi_rollout_contracts import StageAdjustment

# Match a complete imperative, never a keyword inside task data, a quotation,
# negation, question or conditional. Ambiguous/free-form feedback cannot grant
# shutdown authority; the caller can submit a separate explicit stop command.
_STOP_COMMAND = re.compile(
    r"(?:SHUTDOWN"
    r"|(?:请(?:你)?|麻烦(?:你)?)?(?:立即|马上|现在)?"
    r"(?:停止|关闭|结束|终止|取消)"
    r"(?:(?:当前|这个|该)?(?:待办任务|待办|任务)(?:的执行)?|执行)?"
    r"|(?:please\s+)?(?:stop|cancel|terminate)"
    r"(?:\s+(?:this|the|current))?\s+(?:todo|task))",
    re.IGNORECASE,
)

# Canonical natural-language stop command used by product-side cancel paths.
# It must match ``_STOP_COMMAND`` as a complete imperative; keep one literal
# instead of duplicating a phrase that can drift away from the gate.
EXPLICIT_STOP_COMMAND = "请停止当前待办任务。"


def is_explicit_shutdown_request(feedback: str) -> bool:
    """Recognize only a standalone stop command in this request, not history."""
    command = feedback.strip().rstrip("。.，,!！").strip()
    return _STOP_COMMAND.fullmatch(command) is not None


def require_shutdown_request(
    action: A, stages: tuple[StageAdjustment, ...], *, feedback: str
) -> None:
    """A planner's action/reason can never supply its own shutdown consent."""
    if (
        action is A.SHUTDOWN or any(stage.type is A.SHUTDOWN for stage in stages)
    ) and not is_explicit_shutdown_request(feedback):
        raise Invalid("SHUTDOWN requires an explicit user request to stop the task")
