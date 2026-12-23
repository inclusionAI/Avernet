"""Product-owned projection of one authorized DSL snapshot. Never dispatch work."""

from __future__ import annotations

from dataclasses import dataclass
import time
import json

from ..domain.errors import TaskStateError
from ..domain.identity import (
    parse_scoped_bot_identity,
    resolve_scoped_entry_bot_identity,
)
from ..domain.models import (
    AcceptanceCriteria,
    AcceptanceResult,
    AcceptanceVerdict,
    Context,
    Goal,
    Relation,
    RuntimeInfo,
    Status,
    TaskExecutionGraph,
    TaskNode,
    TaskSpec,
)

MODE = "context_collab"
REVIEW = "waiting_for_manual_review"
CLOSED = {Status.SUCCESS, Status.CANCELLED, Status.FAILED, Status.DONE}
STATES = {
    "CREATED": Status.PENDING,
    "RUNNING": Status.RUNNING,
    "AWAITING_REVIEW": Status.HUNG,
    "BLOCKED": Status.PENDING,
    "RUN_BLOCKED": Status.PENDING,
    "SUCCEEDED": Status.SUCCESS,
    "CANCELLED": Status.CANCELLED,
    "FAILED": Status.FAILED,
    "SUPERSEDED": Status.CANCELLED,
}


def owns(graph: TaskExecutionGraph) -> bool:
    return (
        getattr(graph, "extend_props", {})
        .get("execution_config", {})
        .get("orchestration_mode")
        == MODE
    )


@dataclass(frozen=True)
class Advancement:
    reason: str | None = None
    review: bool = False
    uncertain: bool = False
    blocked: tuple[int, ...] = ()
    active: bool = False


def advancement(state) -> Advancement:
    """Inspect live leaves, not lossy rollout enums or Worker prose."""
    heads = {r["id"] for r in state.heads()}
    stages = [s for s in state.stages if s["rollout_id"] in heads]
    prefixes = tuple(f"{rid}:" for rid in heads)
    pending = [
        op
        for key, v in state.invocations.items()
        if key.startswith(prefixes)
        and v.get("status") != "SUPERSEDED"
        and (op := v.get("op"))
    ]
    if (
        state.collet["status"] == "BLOCKED"
        or any(op["status"] == "UNKNOWN" for op in pending)
        or any(
            d["status"] in {"DELIVERY_UNKNOWN", "CANCEL_PENDING"}
            for d in state.dispatches.values()
        )
    ):
        return Advancement(uncertain=True)
    review = any(s["status"] == "AWAITING_REVIEW" for s in stages)
    blocked = tuple(
        s["id"]
        for s in stages
        if s["status"] == "RUN_BLOCKED"
        and state.tasks[s["active_task_id"]]["status"] == "RUN_BLOCKED"
    )
    active = any(s["status"] in {"RUNNING", "CREATED"} for s in stages) or any(
        op["status"] in {"RESERVED", "SENDING"} for op in pending
    )
    if review and not active and not blocked:
        return Advancement(review=True)
    if state.collet["status"] in {"SUCCEEDED", "FAILED"}:
        return Advancement(reason=state.collet["status"], review=review, active=active)
    return Advancement(
        reason="RUN_BLOCKED" if blocked else None, blocked=blocked, active=active
    )


def _node_id(cid, sid):
    return f"cc-{cid}-{sid}"


def _stage_node(graph, state, stage, previous, now, live, attempts):
    cid, sid = state.collet["id"], stage["id"]
    task = state.tasks[stage["active_task_id"]]
    spec = task["spec"]
    raw = stage["status"] if live else "SUPERSEDED"
    status = STATES[raw]
    deps = [item["stage_rollout_id"] for item in spec["dependencies"]]
    # A revision replaces the task within a Stage, never its structural identity.
    # Relay carries cumulative evidence. Only the immediate baton is a tree edge.
    parent = deps[-1] if deps and (spec.get("relay") or len(deps) == 1) else None
    parent_id = _node_id(cid, parent) if parent else graph.task_id
    identity = stage["assignee_uuid"]
    bot, owner = parse_scoped_bot_identity(identity) or (identity, None)
    props = dict(
        collet_id=cid,
        rollout_id=stage["rollout_id"],
        stage_rollout_id=sid,
        runtime_task_id=task["task_id"],
        runtime_status=raw,
        dependencies=deps,
    )
    if owner:
        props["assignee_owner_id"] = owner
    group = spec.get("group")
    # Do not inherit a prior task's provider session while a replacement is sending.
    attempt = attempts.get(task["task_id"])
    if attempt:
        props["attempt"] = attempt["attempt_no"]
        route = attempt["members"].get(identity, {}).get("route") or {}
        if route.get("session_id"):
            props["session_id"] = route["session_id"]
    if group:
        props["session_id"] = group["session_id"]
        bot = group.get("group_id")
        if bot:
            props["group_id"] = bot
        props.pop("assignee_owner_id", None)
    checks = [
        AcceptanceCriteria(str(i), value)
        for i, value in enumerate(spec["acceptance"], 1)
    ]
    goal = Goal(spec["objective"], checks)
    same = (
        previous
        and previous.run_info.extend_props.get("runtime_task_id") == task["task_id"]
    )
    info = RuntimeInfo(
        run_mode="coop_group" if group else "single_bot",
        assignee=bot,
        start_time=previous.run_info.start_time if same else now,
        end_time=((previous.run_info.end_time if same else None) or now)
        if status in CLOSED
        else None,
        progress_reason={
            "BLOCKED": "等待前序依赖恢复",
            "AWAITING_REVIEW": "等待人工审核",
            "RUN_BLOCKED": "等待发起方判断下一步",
        }.get(raw),
        failure_reason=REVIEW
        if raw == "AWAITING_REVIEW"
        else stage.get("error_msg") or None,
        output={
            "artifacts": [{"artifact_id": a["artifact_id"]} for a in stage["artifacts"]]
        },
        extend_props=props,
    )
    if status == Status.SUCCESS:
        info.acceptance_result = AcceptanceResult(
            AcceptanceVerdict.DONE,
            [
                dict(id=str(i), passed=a["passed"], summary=a["reason"])
                for i, a in enumerate(stage["acceptances"], 1)
            ],
        )
    node = TaskNode(
        _node_id(cid, sid),
        graph.task_id,
        status,
        TaskSpec(Context(), goal),
        info,
        graph,
    )
    return node, Relation(parent_id, node.node_id)


def root_status(graph, status, reason=None):
    root = next(n for n in graph.tasks if n.node_id == graph.task_id)
    graph.status = root.status = status
    root.run_info.failure_reason = reason
    root.run_info.end_time = (
        int(time.time() * 1000) if status != Status.RUNNING else None
    )
    if status == Status.HUNG:
        graph.extend_props["hung_reason"] = reason
    else:
        graph.extend_props.pop("hung_reason", None)
    return root


def project(graph: TaskExecutionGraph, state, sequence: int):
    """One replayable CAS mutation. A Collet cannot accept a Goal."""
    if not owns(graph):
        raise TaskStateError("cannot adopt a historical execution")
    cid, rev = state.collet["id"], state.collet["revision"]
    props = graph.extend_props
    old_seq = props.get("collab_round", 0)
    if graph.status in CLOSED or sequence < old_seq:
        return None, [], False
    if sequence == old_seq:
        if props["collet_id"] != cid:
            raise TaskStateError("conflicting execution round")
        if rev <= props["collet_revision"]:
            return None, [], False
    live = {r["id"] for r in state.heads()}
    old = {
        n.node_id: n
        for n in graph.tasks
        if n.run_info.extend_props.get("collet_id") == cid
    }
    now = int(time.time() * 1000)
    attempts = {}
    for dispatch in state.dispatches.values():
        tid = dispatch["task_id"]
        if tid not in attempts or dispatch["attempt_no"] > attempts[tid]["attempt_no"]:
            attempts[tid] = dispatch
    pairs = [
        _stage_node(
            graph,
            state,
            s,
            old.get(_node_id(cid, s["id"])),
            now,
            s["rollout_id"] in live,
            attempts,
        )
        for s in state.stages
    ]
    ids = {n.node_id for n, _ in pairs}
    if any(e.src_id != graph.task_id and e.src_id not in ids for _, e in pairs):
        raise TaskStateError("unresolved stage dependency")
    plan = advancement(state)
    graph.tasks = [n for n in graph.tasks if n.node_id not in old] + [
        n for n, _ in pairs
    ]
    graph.relations = [r for r in graph.relations if r.dst_id not in old] + [
        r for _, r in pairs
    ]
    props.update(
        collab_round=sequence,
        collet_id=cid,
        collet_revision=rev,
        collet_status=state.collet["status"],
    )
    graph.loop_round = sequence - 1
    root = next(n for n in graph.tasks if n.node_id == graph.task_id)
    if state.collet["status"] == "CANCELLED":
        for node, _ in pairs:
            if node.status not in CLOSED:
                node.status = Status.CANCELLED
                node.run_info.end_time = now
        root_status(graph, Status.CANCELLED, "manual_stop")
    elif (
        sequence > old_seq
        or graph.status != Status.HUNG
        or props.get("hung_reason") == REVIEW
    ):
        if plan.review and not plan.reason:
            root_status(graph, Status.HUNG, REVIEW)
        else:
            root_status(graph, Status.RUNNING)
    else:
        for node, _ in pairs:
            if node.run_info.extend_props["stage_rollout_id"] in plan.blocked:
                node.status = Status.HUNG
    root.run_info.progress_reason = (
        "等待核实外部操作结果"
        if plan.uncertain
        else "等待发起方验收或继续处理"
        if plan.reason
        else None
    )
    return None, [], True


def advance_round(row, cid, sequence):
    props = json.loads(row.graph_extend_props)
    props.update(
        collet_id=cid, collab_round=sequence, collet_revision=0, collet_status=None
    )
    row.graph_extend_props = json.dumps(props, ensure_ascii=False)
    row.graph_loop_round = sequence - 1
    row.graph_version += 1


def initialize_root(graph, task_info):
    root = root_status(graph, Status.RUNNING)
    root.run_info.run_mode = "single_bot"
    bot, owner = resolve_scoped_entry_bot_identity(
        task_info.owner_bot_id, task_info.owner_user_id
    )
    root.run_info.assignee = bot
    root.run_info.extend_props["assignee_owner_id"] = owner
    graph.extend_props["runtime_profile"] = {"recovery_strategy": MODE}
