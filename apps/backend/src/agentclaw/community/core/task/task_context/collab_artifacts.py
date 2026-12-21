"""Publish verified delivery text under the product node, never reparent a DSL manifest."""

from __future__ import annotations

import time

from ..domain.errors import TaskStateError
from .collab_projection import _node_id
from .task_artifact.artifact_publish import compose_artifact_record
from .task_artifact.models import ArtifactKind, TextContent


def stage_records(graph, state, reader):
    """Read outside the graph lock. Publish only active, accepted Stage evidence."""
    if reader is None:
        return []
    cid = state.collet["id"]
    live = {r["id"] for r in state.heads()}
    existing = {n.node_id: n for n in graph.tasks}
    result = []
    for stage in state.stages:
        if stage["rollout_id"] not in live or stage["status"] != "SUCCEEDED":
            continue
        tid = stage["active_task_id"]
        node_id = _node_id(cid, stage["id"])
        previous = existing.get(node_id)
        if previous:
            props = previous.run_info.extend_props
            if (
                props.get("runtime_task_id") == tid
                and props.get("runtime_status") == "SUCCEEDED"
            ):
                continue
        attempt_id = state.tasks[tid]["accepted_dispatch_id"]
        dispatch = state.dispatches[attempt_id]
        seen = set()
        for reference in stage["artifacts"]:
            record = reader.get(reference["artifact_id"], cid)
            member = dispatch["members"].get(record["creator_bot"])
            if (
                record["task_id"] != tid
                or record["attempt_id"] != attempt_id
                or not member
                or not member.get("route")
            ):
                raise TaskStateError(
                    "artifact does not belong to the accepted Stage attempt"
                )
            if record["content_hash"] in seen:
                continue
            seen.add(record["content_hash"])
            result.append(
                compose_artifact_record(
                    task_id=graph.task_id,
                    node_id=node_id,
                    attempt=dispatch["attempt_no"],
                    scope_session_id=member["route"]["session_id"],
                    kind=ArtifactKind.TEXT,
                    content=TextContent(record["content"]),
                    artifact_name=record["name"],
                    creator=record["creator_bot"],
                    now_ms=int(time.time() * 1000),
                )
            )
    return result
