"""Pure policy helpers for Relay runtime recovery.

These helpers turn the authoritative Bot/Relay state graph into two recovery
rules:

1.  how long a silently successful runtime may remain unreported after the
    service first observes terminal success before a recovery is scheduled, and
2.  which recovery action a same-session resume should continue from.

The module deliberately contains pure helpers only.  Transport, probing, and the
state-machine RecoveryLoop remain in their own modules.
"""

from __future__ import annotations

from typing import Any

from agentclaw.community.core.task.domain.models import TaskNode

_RELAY_TERMINAL_SUCCESS_UNREPORTED_SECONDS = (360.0, 600.0, 900.0)


def terminal_success_unreported_seconds(attempts: int) -> float:
    """Return the current silent-success timeout in seconds."""
    attempts = max(int(attempts), 0)
    index = min(
        attempts,
        len(_RELAY_TERMINAL_SUCCESS_UNREPORTED_SECONDS) - 1,
    )
    return _RELAY_TERMINAL_SUCCESS_UNREPORTED_SECONDS[index]


def resolve_relay_resume_step(
    task_id: str,
    node: TaskNode,
    graph: Any,
) -> str | None:
    """Return the minimal recovery action from authoritative Relay context.

    The returned caller-local label is not persisted and is not a task-loop
    protocol step. ``context`` means the graph projection is unavailable; the
    resumed runtime must read context before choosing what to do.
    """
    # Backend accepted state is authoritative and must win over a stale local
    # projection. Local state is read by task-loop inside the resumed runtime,
    # not copied into backend node properties or inferred here.
    try:
        context = graph.get_node_context(task_id, node.node_id)
    except Exception:  # noqa: BLE001 - graph history is optional at this boundary
        return "context"
    if context is None:
        return "context"
    if context.accepted_plan_report is not None:
        return "dispatch"
    if context.accepted_execution_patch is not None:
        return "plan"
    return "execute"


def relay_resume_attempts(
    node: TaskNode,
    current: dict[str, Any],
) -> int:
    """Return the already delivered same-session resume budget for this node."""
    persisted = getattr(node.run_info, "extend_props", {}).get(
        "relay_harness_resume_attempts"
    )
    if persisted is not None:
        try:
            return int(persisted)
        except (TypeError, ValueError):
            pass
    try:
        return int(current.get("resume_attempts") or 0)
    except (TypeError, ValueError):
        return 0
