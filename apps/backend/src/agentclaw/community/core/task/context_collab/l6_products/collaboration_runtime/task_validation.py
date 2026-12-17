"""Task-command preflight, repeated under the committing Collet lock."""

import re
import time

from ...errors import (
    ContextCollabTaskConflict,
    ContextCollabTaskValidationError,
    TaskRejectionReason as Reason,
)
from .interpreter import FINAL


def validate_artifact_id(value):
    if type(value) is not str or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        raise ContextCollabTaskValidationError(Reason.INVALID_ARTIFACT_ID)


def validate_finish_evidence(payload):
    refs = payload.get("evidence_refs")
    if (
        set(payload) != {"evidence_refs"}
        or type(refs) is not list
        or not 1 <= len(refs) <= 100
    ):
        raise ContextCollabTaskValidationError(Reason.INVALID_FINISH_EVIDENCE)
    for reference in refs:
        validate_artifact_id(reference)
    if len(set(refs)) != len(refs):
        raise ContextCollabTaskValidationError(Reason.INVALID_FINISH_EVIDENCE)


def validate_task_transition(state, task, stage, event):
    # Reads remain available for diagnostics. Receipts must be checked by the
    # caller BEFORE this guard so successful commands replay after termination.
    if event == "read_dependencies":
        return
    rollout = next(r for r in state.rollouts if r["id"] == stage["rollout_id"])
    terminal_ancestor = any(
        record.get("status") in FINAL
        and (stage["node_key"] == key or stage["node_key"].startswith(key + "/"))
        for key, record in state.invocations.items()
    )
    if (
        state.collet["status"] in FINAL
        or rollout["status"] in FINAL
        or rollout["id"] not in {r["id"] for r in state.heads()}
        or terminal_ancestor
        or time.time() > state.snapshot["deadline"]
    ):
        raise ContextCollabTaskConflict(Reason.EXECUTION_ALREADY_TERMINAL)
    if event == "report_final" and task["spec"]["relay"] and task["proposal"] is None:
        raise ContextCollabTaskConflict(Reason.RELAY_DECISION_REQUIRED)
