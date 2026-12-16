"""Atomic Relay leaf convergence when the target Bot lacks task-loop installed."""

from __future__ import annotations

import time
from typing import Any

from agentclaw.community.core.task.domain.errors import TaskStateError
from agentclaw.community.core.task.domain.models import (
    NodeAction,
    NodeActionEvent,
    NodeOpResult,
    RelationType,
    Status,
    TaskExecutionGraph,
)
from agentclaw.community.core.task.task_context.relay_report import (
    _relay_graph_output,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_publish import (
    default_publish_service,
)


def complete_relay_fallback_node(
    graph_service: Any,
    task_id: str,
    node_id: str,
    *,
    status: Status,
    output_text: str | None = None,
    progress_reason: str | None = None,
    failure_reason: str | None = None,
    extend_props_patch: dict[str, Any] | None = None,
) -> NodeOpResult | None:
    """Atomically converge a Relay leaf node that ran without task-loop installed.

    Runs in one graph version-retry transaction so node status, graph status,
    gaps, output and artifacts transition together. Returns ``None`` without
    writing if the node is no longer an eligible RUNNING leaf or already has
    an accepted ``EXECUTION_RESULT`` receipt for its current attempt.
    """
    if status not in {Status.SUCCESS, Status.HUNG}:
        raise TaskStateError(
            f"complete_relay_fallback_node requires SUCCESS or HUNG, got {status}"
        )

    now = int(time.time() * 1000)

    def mutation(graph: TaskExecutionGraph):
        if not graph.is_relay:
            raise TaskStateError("task is not in relay mode")
        node = graph_service._require_node(graph, node_id)
        if node.status != Status.RUNNING:
            return None, None, False
        if node.run_info.extend_props.get("task_loop_skill_installed") is not False:
            return None, None, False
        has_successor = any(
            relation.src_id == node_id and relation.type == RelationType.DEPENDENCY
            for relation in graph.relations
        )
        if has_successor:
            return None, None, False
        attempt = int(node.run_info.extend_props.get("harness_retries", 0) or 0)
        receipts = graph.extend_props.get("_relay_report_receipts") or {}
        if f"{node_id}:EXECUTION_RESULT:{attempt}" in receipts:
            return None, None, False

        origin_status = node.status
        if extend_props_patch:
            node.run_info.extend_props.update(extend_props_patch)
        node.run_info.extend_props["task_loop_fallback_converged"] = True
        node.run_info.end_time = now

        if status == Status.SUCCESS:
            final_text = str(output_text or "").strip() or "bot_replied_in_session"
            node.run_info.output["result"] = final_text
            node.run_info.progress_reason = (
                progress_reason or "task_loop_uninstalled_fallback_completed"
            )
            node.run_info.failure_reason = None
            node.status = Status.SUCCESS
            graph.status = Status.DONE
            graph.extend_props.pop("hung_reason", None)
            graph.extend_props["gaps"] = []
            graph.output = _relay_graph_output(graph)
            graph.output["result"] = final_text
            graph.output["final_conclusion"] = final_text
            transition_reason = "task_loop_uninstalled_fallback_completed"
        else:
            reason = str(failure_reason or "task_loop_uninstalled_fallback_failed")[
                :500
            ]
            node.run_info.progress_reason = progress_reason or None
            node.run_info.failure_reason = reason
            node.status = Status.HUNG
            graph.status = Status.HUNG
            graph.extend_props["hung_reason"] = reason
            graph.output = _relay_graph_output(graph)
            transition_reason = reason

        default_publish_service().capture_node(
            graph,
            node,
            artifact_patch=None,
            now_ms=now,
            derive_text_from_output=(status == Status.SUCCESS),
        )
        next_seq = len(node.run_info.action_log) + 1
        graph_repo = getattr(graph_service, "_graph_repo", None)
        if graph_repo is not None:
            next_seq = max(
                next_seq,
                graph_repo.next_action_seq(task_id, node_id),
            )
        event = NodeActionEvent(
            seq=next_seq,
            ts=now,
            action=NodeAction.TRANSITION,
            loop_round=graph.loop_round,
            attempt=attempt,
            status_from=origin_status,
            status_to=node.status,
            payload={"reason": transition_reason, "__node_id": node_id},
        )
        node.run_info.action_log.append(event)
        return (
            NodeOpResult(
                task_id=task_id,
                node_id=node_id,
                success=True,
                prev_status=origin_status,
                new_status=node.status,
            ),
            [event],
            True,
        )

    return graph_service._mutate_with_version_retry(task_id, mutation)
