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


# The one system-generated stop command (todo cancellation), declared next to
# the consent grammar it must satisfy. The interactive shutdown path treats
# this text exactly like a human stop request: it has to fullmatch
# ``_STOP_COMMAND`` or every legitimate replan SHUTDOWN decision is rejected by
# ``require_shutdown_request`` and the cancellation retries for hours
# (CDO 2026-12-16: ``SHUTDOWN requires an explicit user request to stop the
# task``). The pre-fix text ``请停止当前待办执行。`` missed the grammar
# (``待办执行`` lacks the ``的`` the noun-object alternative requires).
EXPLICIT_STOP_COMMAND = "请停止当前待办任务的执行。"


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
