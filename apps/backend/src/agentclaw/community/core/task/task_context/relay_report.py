"""Atomic graph transition for the new two-event Relay reporting contract."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from dataclasses import asdict
from enum import Enum
from typing import Any

from agentclaw.community.core.task.domain.errors import TaskStateError
from agentclaw.community.core.task.domain.identity import (
    is_dispatchable_single_bot_assignee,
    parse_scoped_bot_identity,
)
from agentclaw.community.core.task.domain.models import (
    NodeAction,
    NodeActionEvent,
    Relation,
    RelationType,
    RuntimeInfo,
    Status,
    TaskExecutionGraph,
    TaskNode,
    TaskNodePatch,
    TaskReportCommand,
    TaskReportEventType,
    TaskReportResult,
    TaskReportStatus,
    TaskRuntimeProfile,
)
from agentclaw.community.core.task.task_context.task_graph_support import (
    _relay_graph_output,
    _used_executor_ids,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_publish import (
    default_publish_service,
)
from agentclaw.community.core.task.task_dispatch.strategies import GroupFormation


def _planned_relay_group_formation(value: Any) -> dict[str, Any]:
    """Validate the reviewed HIT_MULTI_BOTS plan without accepting a group ID."""
    if not isinstance(value, dict):
        raise TaskStateError("planned coop_group requires pending_group_formation")
    try:
        formation = GroupFormation.from_dict(value)
    except (KeyError, TypeError, ValueError) as exc:
        raise TaskStateError("invalid pending_group_formation") from exc

    bot_ids = [str(item).strip() for item in formation.bot_ids]
    if len(bot_ids) < 2 or len(set(bot_ids)) != len(bot_ids):
        raise TaskStateError("planned coop_group requires at least two distinct bots")

    if formation.collab_mode != "manager_worker":
        raise TaskStateError(
            "Relay coop_group plans require manager_worker collaboration"
        )

    manager_bot_id = str(formation.extend_props.get("manager_bot_id") or "").strip()
    if not manager_bot_id or manager_bot_id not in bot_ids:
        raise TaskStateError("planned coop_group requires a manager bot in bot_ids")
    if set(formation.extend_props) != {"manager_bot_id"}:
        raise TaskStateError(
            "pending_group_formation extend_props supports only manager_bot_id"
        )

    members = formation.members_info if formation.members_info is not None else []
    member_managers: list[str] = []
    if not isinstance(members, list):
        raise TaskStateError("pending_group_formation members_info must be a list")
    for member in members:
        if not isinstance(member, dict):
            raise TaskStateError(
                "pending_group_formation members_info entries must be objects"
            )
        role = str(member.get("role") or "").strip().lower()
        if role in {"manager", "master"}:
            member_managers.append(str(member.get("bot_id") or ""))
    if member_managers != [manager_bot_id]:
        raise TaskStateError(
            "planned coop_group requires exactly one manager/master member"
        )

    return formation.to_dict()


def _search_receipt_for_generation(node: TaskNode, relay_token: str) -> list[dict]:
    """Return candidate records from the current generation's successful search.

    The search endpoint records the authoritative candidate list in the node's
    action log before Bot-side selection. Keeping the receipt keyed by a token
    fingerprint prevents a failed search or a previous generation from becoming
    the source of a successor assignee.
    """

    fingerprint = hashlib.sha256(relay_token.encode()).hexdigest()
    for event in reversed(node.run_info.action_log):
        payload = event.payload
        if event.action != NodeAction.DISPATCH:
            continue
        if payload.get("phase") != "search":
            continue
        if payload.get("relay_token_fingerprint") != fingerprint:
            continue
        if payload.get("action_result") != "search":
            raise TaskStateError(
                "successor PLAN_RESULT requires a successful candidate search"
            )
        candidates: list[dict] = []
        for item in payload.get("candidates") or []:
            if not isinstance(item, dict):
                continue
            bot_id = str(item.get("bot_id") or "").strip()
            if bot_id:
                candidates.append(item)
        return candidates
    raise TaskStateError(
        "successor PLAN_RESULT requires a current-generation candidate search"
    )


def _searched_runtime_identity(bot_id: str) -> tuple[str, str | None]:
    """Project a searched external identity to the node's split runtime form.

    Search candidates currently carry the external authoritative identity
    (``bot_id:owner_id``); Relay runtime state stores ``run_info.assignee`` as the
    product Bot ID and ``assignee_owner_id`` separately. Compare both parts so
    the owner scope still cannot be changed by a successor plan.
    """
    normalized = str(bot_id or "").strip()
    scoped = parse_scoped_bot_identity(normalized)
    if scoped is not None:
        return scoped
    return normalized, None


def _validate_successor_candidate_origin(
    node: TaskNode, relay_token: str, successor: TaskNode
) -> None:
    candidates = _search_receipt_for_generation(node, relay_token)
    mode = successor.run_info.run_mode
    if mode == "bbs":
        return
    runtime_identities = {
        _searched_runtime_identity(str(candidate.get("bot_id") or ""))
        for candidate in candidates
        if str(candidate.get("bot_id") or "").strip()
    }
    if not runtime_identities:
        raise TaskStateError(
            "successor PLAN_RESULT requires at least one searched candidate"
        )
    if mode == "single_bot":
        assignee = str(successor.run_info.assignee or "").strip()
        owner = str(
            successor.run_info.extend_props.get("assignee_owner_id") or ""
        ).strip() or None
        if (assignee, owner) not in runtime_identities:
            raise TaskStateError(
                "successor PLAN_RESULT assignee must come from searched candidates"
            )
        return
    if mode == "coop_group":
        candidate_ids = {
            str(candidate.get("bot_id") or "").strip()
            for candidate in candidates
            if str(candidate.get("bot_id") or "").strip()
        }
        formation = successor.run_info.extend_props.get("pending_group_formation")
        if not isinstance(formation, dict) or not isinstance(formation.get("bot_ids"), list):
            return
        for bot_id in formation["bot_ids"]:
            if str(bot_id).strip() not in candidate_ids:
                raise TaskStateError(
                    "successor PLAN_RESULT group members must come from searched candidates"
                )


def _searched_assignee_name(
    node: TaskNode, relay_token: str, successor: TaskNode
) -> str | None:
    """Return the searched Bot name for the selected single-bot successor."""
    selected = (
        str(successor.run_info.assignee or "").strip(),
        str(successor.run_info.extend_props.get("assignee_owner_id") or "").strip()
        or None,
    )
    for candidate in _search_receipt_for_generation(node, relay_token):
        bot_id = str(candidate.get("bot_id") or "").strip()
        if _searched_runtime_identity(bot_id) == selected:
            name = str(candidate.get("name") or "").strip()
            return name or bot_id
    return None


def _validate_successor_executor_reuse(
    graph: TaskExecutionGraph, successor: TaskNode,
) -> None:
    """Enforce S5D exclusion from graph facts, independent of optional trace."""
    runtime = successor.run_info
    if runtime.run_mode == "single_bot":
        selected = {
            (
                str(runtime.assignee or "").strip(),
                str(runtime.extend_props.get("assignee_owner_id") or "").strip() or None,
            )
        }
    elif runtime.run_mode == "coop_group":
        formation = runtime.extend_props["pending_group_formation"]
        selected = {
            _searched_runtime_identity(bot_id) for bot_id in formation["bot_ids"]
        }
    else:
        # BBS has no executor until a claim is accepted.
        return
    used = {_searched_runtime_identity(bot_id) for bot_id in _used_executor_ids(graph)}
    # Legacy bare identities cannot prove a different owner. Explicit, distinct
    # owner scopes remain distinct Bots; missing scope must not bypass exclusion.
    if any(
        bot_id == used_bot and (owner is None or used_owner is None or owner == used_owner)
        for bot_id, owner in selected
        for used_bot, used_owner in used
    ):
        raise TaskStateError(
            "successor PLAN_RESULT cannot reuse a current or historical executor"
        )


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def _fingerprint(command: TaskReportCommand) -> str:
    # An unpersisted planning node must not carry a graph reference. This also
    # keeps the canonical content independent of a Backend-generated node ID.
    event = command.event
    if isinstance(event, TaskNode) and event.node_run_graph is not None:
        raise TaskStateError("planned relay node cannot carry a graph reference")
    canonical = {
        "task_id": command.task_id,
        "node_id": command.node_id,
        "event_id": command.event_id,
        "relay_token": command.relay_token,
        "event_type": command.event_type.value,
        "event": asdict(event) if event is not None else None,
        "progress_reason": command.progress_reason,
        "failure_reason": command.failure_reason,
        "task_acceptance_result": (
            asdict(command.task_acceptance_result)
            if command.task_acceptance_result is not None
            else None
        ),
        "trace": asdict(command.trace) if command.trace is not None else None,
    }
    # 终态最终产物参与 event fingerprint。仅在携带时加入键,保持旧无产物报文
    # 的 fingerprint 兼容,避免发布后历史 event_id 重放被误判冲突。
    if command.artifact_patch is not None:
        canonical["artifacts"] = [asdict(item) for item in command.artifact_patch]
    raw = json.dumps(
        _json_value(canonical),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _result_from_record(record: dict[str, Any]) -> TaskReportResult:
    result = record["result"]
    return TaskReportResult(
        status=TaskReportStatus(result["status"]),
        target_node_id=result.get("target_node_id"),
        task_completed=bool(result.get("task_completed")),
        task_hung=bool(result.get("task_hung")),
        bbs_publish_pending=bool(result.get("bbs_publish_pending")),
    )


def accepted_plan_report(graph: Any, node_id: str) -> TaskReportResult | None:
    attempt = 0
    for node in graph.tasks:
        if node.node_id == node_id:
            attempt = int(node.run_info.extend_props.get("harness_retries", 0) or 0)
            break
    record = (graph.extend_props.get("_relay_report_receipts") or {}).get(
        f"{node_id}:PLAN_RESULT:{attempt}"
    )
    return _result_from_record(record) if record else None


def apply_relay_report(
    graph_service: Any, command: TaskReportCommand
) -> TaskReportResult:
    """Persist the graph transition and its replay receipt in one graph write."""
    if not command.task_id or not command.node_id:
        raise TaskStateError("relay report requires task_id and node_id")
    if not command.event_id or not command.relay_token:
        raise TaskStateError("relay report requires event_id and relay_token")
    if not isinstance(command.event_type, TaskReportEventType):
        raise TaskStateError("unsupported relay report event type")
    digest = _fingerprint(command)
    now = int(time.time() * 1000)

    def mutation(graph):
        if not graph.is_relay:
            raise TaskStateError("task is not in relay mode")
        node = graph_service._require_node(graph, command.node_id)
        event_records = dict(graph.extend_props.get("_relay_report_event_ids") or {})
        prior_event = event_records.get(command.event_id)
        if prior_event is not None:
            if prior_event["fingerprint"] != digest:
                raise TaskStateError("relay event_id conflicts with an accepted event")
            receipt = (graph.extend_props.get("_relay_report_receipts") or {}).get(
                prior_event["receipt_key"]
            )
            if receipt is None:
                raise TaskStateError("relay event receipt is missing")
            return _result_from_record(receipt), None, False
        current_token = str(node.run_info.extend_props.get("relay_token") or "")
        if not current_token or not hmac.compare_digest(
            current_token, command.relay_token
        ):
            raise TaskStateError("relay execution attempt has expired")

        def validate_execution_report() -> None:
            patch = command.event
            if not isinstance(patch, TaskNodePatch):
                raise TaskStateError("EXECUTION_RESULT requires TaskNodePatch")
            if patch.task_id != command.task_id or patch.node_id != command.node_id:
                raise TaskStateError("execution patch targets another node")
            if command.task_acceptance_result is not None:
                raise TaskStateError("execution report cannot carry task acceptance")
            decision = str(patch.execution_decision or "").upper()
            if decision not in {"ACCEPTED", "DECLINED"}:
                raise TaskStateError("execution_decision must be ACCEPTED or DECLINED")
            if decision == "ACCEPTED":
                if patch.actual_goal is None or patch.local_acceptance_result is None:
                    raise TaskStateError(
                        "accepted execution requires goal and local acceptance"
                    )
            elif (
                patch.actual_goal is not None
                or patch.local_acceptance_result is not None
                or patch.output_patch
                or getattr(patch, "artifact_patch", None) is not None
            ):
                # DECLINED 夹带 artifacts 属非法事件(§4):整体拒绝,不静默丢弃。
                raise TaskStateError("declined execution cannot carry business facts")
            return decision, patch

        # An EXECUTION_RESULT for a node that stopped on waiting_for_user_input is
        # the user's reply: reopen the node as its next execution attempt so the
        # report can be accepted and the node can close again. It runs only
        # after the report passed validation, so a rejected report changes nothing.
        resumed_from: Status | None = None
        if (
            command.event_type == TaskReportEventType.EXECUTION_RESULT
            and node.status == Status.HUNG
            and str(node.run_info.failure_reason or "").startswith(
                "waiting_for_user_input"
            )
            and not any(edge.src_id == command.node_id for edge in graph.relations)
        ):
            validate_execution_report()
            previous_attempt = int(
                node.run_info.extend_props.get("harness_retries", 0) or 0
            )
            receipts = graph.extend_props.setdefault("_relay_report_receipts", {})
            previous_plan = receipts.pop(f"{command.node_id}:PLAN_RESULT", None)
            if previous_plan is not None:
                receipts[
                    f"{command.node_id}:PLAN_RESULT:{previous_attempt}"
                ] = previous_plan
            node.run_info.extend_props["harness_retries"] = previous_attempt + 1
            node.run_info.extend_props["user_resume_count"] = (
                int(node.run_info.extend_props.get("user_resume_count", 0) or 0) + 1
            )
            node.run_info.failure_reason = None
            node.run_info.end_time = None
            node.status = Status.RUNNING
            graph.status = Status.RUNNING
            graph.extend_props.pop("hung_reason", None)
            resumed_from = Status.HUNG
        attempt = int(node.run_info.extend_props.get("harness_retries", 0) or 0)
        key = (
            f"{command.node_id}:EXECUTION_RESULT:{attempt}"
            if command.event_type == TaskReportEventType.EXECUTION_RESULT
            else f"{command.node_id}:PLAN_RESULT:{attempt}"
        )
        receipts = dict(graph.extend_props.get("_relay_report_receipts") or {})
        previous = receipts.get(key)
        if previous is not None:
            if previous["fingerprint"] != digest:
                raise TaskStateError("relay report conflicts with an accepted event")
            return _result_from_record(previous), None, False
        has_successor = any(edge.src_id == command.node_id for edge in graph.relations)
        if has_successor:
            raise TaskStateError("relay origin has already handed off a successor")

        # Relay execution is Skill-driven and the Bot report is the latest
        # authoritative execution fact. An infrastructure/Harness state may be
        # stale while the Skill is still running or about to report, so it must
        # not gate report acceptance. A terminal report below still decides the
        # node's final state.
        origin_status = node.status
        action_events: list[NodeActionEvent] = []
        # NB: 不再把 trace 注入 action_log payload——trace 的持久载体已改为
        # 上报时逐条独立落 task_trajectory_events 行(mixin._emit_trace_step_rows),
        # 表行即事实,action_log 里再存一份汇总会双源。trace 仍入 _fingerprint
        # (幂等:同 event 不同 trace = 冲突)。
        next_seq = len(node.run_info.action_log) + 1
        graph_repo = getattr(graph_service, "_graph_repo", None)
        if graph_repo is not None:
            next_seq = max(
                next_seq,
                graph_repo.next_action_seq(command.task_id, command.node_id),
            )

        def record_action(
            action: NodeAction,
            payload: dict[str, Any],
            *,
            status_from: Status | None = None,
            status_to: Status | None = None,
        ) -> None:
            nonlocal next_seq
            event_payload = _json_value(dict(payload))
            event_payload["__node_id"] = command.node_id
            event = NodeActionEvent(
                seq=next_seq,
                ts=now,
                action=action,
                loop_round=graph.loop_round,
                attempt=attempt,
                status_from=status_from,
                status_to=status_to,
                payload=event_payload,
            )
            next_seq += 1
            node.run_info.action_log.append(event)
            action_events.append(event)

        if resumed_from is not None:
            record_action(
                NodeAction.RESET,
                {
                    "reason": "user_input_received",
                    "action_result": "resume",
                    "attempt_before": attempt - 1,
                },
                status_from=resumed_from,
                status_to=Status.RUNNING,
            )

        if command.event_type == TaskReportEventType.EXECUTION_RESULT:
            decision, patch = validate_execution_report()
            if decision == "ACCEPTED":
                node.run_info.actual_goal = patch.actual_goal
                node.run_info.acceptance_result = patch.local_acceptance_result
                node.run_info.output.update(patch.output_patch or {})
                # 产物发布点 ①(spec §5.1):ACCEPTED 写点 fold 之后 capture。
                default_publish_service().capture_node(
                    graph,
                    node,
                    artifact_patch=getattr(patch, "artifact_patch", None),
                    now_ms=now,
                    derive_text_from_output=False,
                )
            node.run_info.extend_props["execution_decision"] = decision
            node.run_info.progress_reason = command.progress_reason or None
            node.run_info.failure_reason = (
                patch.failure_reason or command.failure_reason
            )
            record_action(
                NodeAction.EXECUTE,
                {
                    "success": decision == "ACCEPTED",
                    "execution_decision": decision,
                    "actual_goal": asdict(patch.actual_goal)
                    if patch.actual_goal
                    else None,
                    "output": dict(patch.output_patch or {}),
                    "failure_reason": node.run_info.failure_reason,
                },
                status_from=node.status,
                status_to=node.status,
            )
            if decision == "ACCEPTED" and patch.local_acceptance_result is not None:
                record_action(
                    NodeAction.VERIFY,
                    {
                        "verdict": patch.local_acceptance_result.verdict.value,
                        "done_items": list(patch.local_acceptance_result.done_items),
                        "gap_items": list(patch.local_acceptance_result.gap_items),
                    },
                    status_from=node.status,
                    status_to=node.status,
                )
            result = TaskReportResult(TaskReportStatus.APPLIED)
        else:
            if f"{command.node_id}:EXECUTION_RESULT:{attempt}" not in receipts:
                raise TaskStateError("PLAN_RESULT requires accepted execution first")
            if (
                command.event is not None
                and command.artifact_patch is not None
            ):
                raise TaskStateError(
                    "successor PLAN_RESULT events must not carry artifacts"
                )
            next_node = command.event
            acceptance = command.task_acceptance_result
            failure = str(command.failure_reason or "").strip()
            branches = (
                int(isinstance(next_node, TaskNode))
                + int(acceptance is not None)
                + int(bool(failure))
            )
            if branches != 1:
                raise TaskStateError(
                    "PLAN_RESULT requires exactly one plan, completion, or failure"
                )
            if acceptance is not None:
                if acceptance.verdict.value != "DONE":
                    raise TaskStateError("task completion requires passing acceptance")
                node.run_info.progress_reason = command.progress_reason or None
                node.run_info.end_time = now
                node.run_info.failure_reason = None
                node.status = Status.SUCCESS
                graph.status = Status.DONE
                graph.extend_props.pop("hung_reason", None)
                graph.output = _relay_graph_output(graph)
                if command.final_conclusion is not None:
                    graph.output["final_conclusion"] = command.final_conclusion
                graph.extend_props["gaps"] = []
                graph.extend_props["task_acceptance_result"] = _json_value(
                    asdict(acceptance)
                )
                # 产物发布点 ②(spec §5.1):completion 写点同闭包 capture,重复内容
                # 由 select-first 查重吸收。
                default_publish_service().capture_node(
                    graph,
                    node,
                    artifact_patch=command.artifact_patch,
                    now_ms=now,
                    derive_text_from_output=False,
                )
                record_action(
                    NodeAction.PLAN,
                    {
                        "completed": True,
                        "final_conclusion": command.final_conclusion,
                        "task_acceptance_result": asdict(acceptance),
                        "progress_reason": command.progress_reason,
                    },
                    status_from=origin_status,
                    status_to=Status.SUCCESS,
                )
                record_action(
                    NodeAction.TRANSITION,
                    {
                        "reason": "task_completed",
                    },
                    status_from=origin_status,
                    status_to=Status.SUCCESS,
                )
                result = TaskReportResult(TaskReportStatus.APPLIED, task_completed=True)
            elif failure:
                node.run_info.progress_reason = command.progress_reason or None
                node.run_info.end_time = now
                node.status = Status.HUNG
                node.run_info.failure_reason = failure
                graph.status = Status.HUNG
                graph.extend_props["hung_reason"] = failure
                graph.output = _relay_graph_output(graph)
                if command.final_conclusion is not None:
                    graph.output["final_conclusion"] = command.final_conclusion
                default_publish_service().capture_node(
                    graph,
                    node,
                    artifact_patch=command.artifact_patch,
                    now_ms=now,
                    derive_text_from_output=False,
                )
                record_action(
                    NodeAction.PLAN,
                    {
                        "completed": False,
                        "final_conclusion": command.final_conclusion,
                        "failure_reason": failure,
                        "progress_reason": command.progress_reason,
                    },
                    status_from=origin_status,
                    status_to=Status.HUNG,
                )
                record_action(
                    NodeAction.TRANSITION,
                    {
                        "reason": "planning_failed",
                        "failure_reason": failure,
                    },
                    status_from=origin_status,
                    status_to=Status.HUNG,
                )
                result = TaskReportResult(TaskReportStatus.APPLIED, task_hung=True)
            else:
                assert isinstance(next_node, TaskNode)
                if (
                    next_node.task_id != command.task_id
                    or next_node.node_id is not None
                    or next_node.status is not None
                ):
                    raise TaskStateError("PLAN_RESULT requires an unpersisted TaskNode")
                if not next_node.task_spec.goal.objective.strip():
                    raise TaskStateError("planned relay node requires a goal")
                mode = next_node.run_info.run_mode
                assignee = next_node.run_info.assignee
                config = graph.extend_props.get("execution_config") or {}
                allowed = TaskRuntimeProfile.run_modes_from_graph(graph)
                if mode not in allowed:
                    raise TaskStateError(f"planned run mode is not allowed: {mode}")
                if mode == "coop_group" and config.get("intake_session_id"):
                    raise TaskStateError(
                        "Group relay handoff is not supported in the first release"
                    )
                planned_group_formation: dict[str, Any] | None = None
                if mode == "single_bot":
                    if not is_dispatchable_single_bot_assignee(assignee):
                        raise TaskStateError("single_bot plan requires a real bot assignee")
                    assignee = str(assignee or "").strip()
                    scoped_assignee = parse_scoped_bot_identity(assignee)
                    if scoped_assignee is not None:
                        assignee = scoped_assignee[0]
                        next_node.run_info.extend_props["assignee_owner_id"] = (
                            scoped_assignee[1]
                        )
                    next_node.run_info.assignee = assignee
                    if (
                        next_node.run_info.extend_props.get("pending_group_formation")
                        is not None
                    ):
                        raise TaskStateError(
                            "single_bot plan cannot carry a group formation"
                        )
                elif mode == "coop_group":
                    if assignee:
                        raise TaskStateError(
                            "Relay coop_group plan cannot preselect an existing group"
                        )
                    planned_group_formation = _planned_relay_group_formation(
                        next_node.run_info.extend_props.get("pending_group_formation")
                    )
                elif mode == "bbs":
                    if assignee:
                        raise TaskStateError("BBS plan cannot preselect an assignee")
                    if (
                        next_node.run_info.extend_props.get("pending_group_formation")
                        is not None
                    ):
                        raise TaskStateError("BBS plan cannot carry a group formation")
                _validate_successor_candidate_origin(
                    node, command.relay_token, next_node
                )
                _validate_successor_executor_reuse(graph, next_node)
                searched_assignee_name = (
                    _searched_assignee_name(node, command.relay_token, next_node)
                    if mode == "single_bot"
                    else None
                )
                max_rounds = int(config.get("MAX_LOOP", 3))
                node.run_info.progress_reason = command.progress_reason or None
                node.run_info.end_time = now
                if graph.loop_round >= max_rounds:
                    node.status = Status.HUNG
                    node.run_info.failure_reason = "relay round limit reached"
                    graph.status = Status.HUNG
                    graph.extend_props["hung_reason"] = node.run_info.failure_reason
                    record_action(
                        NodeAction.PLAN,
                        {
                            "completed": False,
                            "failure_reason": node.run_info.failure_reason,
                            "progress_reason": command.progress_reason,
                        },
                        status_from=origin_status,
                        status_to=Status.HUNG,
                    )
                    record_action(
                        NodeAction.TRANSITION,
                        {
                            "reason": "relay_round_limit",
                        },
                        status_from=origin_status,
                        status_to=Status.HUNG,
                    )
                    result = TaskReportResult(TaskReportStatus.APPLIED, task_hung=True)
                else:
                    node.status = Status.DONE
                    node.run_info.failure_reason = None
                    graph.extend_props.pop("hung_reason", None)
                    graph.status = Status.RUNNING
                    target_id = f"relay-{uuid.uuid4().hex[:8]}"
                    child = TaskNode(
                        node_id=target_id,
                        task_id=command.task_id,
                        status=Status.PENDING,
                        task_spec=next_node.task_spec,
                        run_info=RuntimeInfo(
                            run_mode=mode,
                            assignee=assignee,
                            progress_reason=command.progress_reason or None,
                            failure_reason=next_node.run_info.failure_reason,
                            extend_props={
                                **next_node.run_info.extend_props,
                                **(
                                    {"assignee_name": searched_assignee_name}
                                    if searched_assignee_name is not None
                                    else {}
                                ),
                                **(
                                    {"pending_group_formation": planned_group_formation}
                                    if planned_group_formation is not None
                                    else {}
                                ),
                                "relay_token": uuid.uuid4().hex,
                            },
                        ),
                        node_run_graph=graph,
                    )
                    child.run_info.extend_props["relay_planned_by"] = command.node_id
                    graph.tasks.append(child)
                    graph.relations.append(
                        Relation(command.node_id, target_id, RelationType.DEPENDENCY)
                    )
                    graph.loop_round += 1
                    if mode == "bbs":
                        graph.extend_props["bbs_mode"] = True
                        graph.extend_props["bbs_node_id"] = target_id
                    record_action(
                        NodeAction.PLAN,
                        {
                            "completed": False,
                            "target_node_id": target_id,
                            "next_task_spec": next_node.task_spec.to_dict(),
                            "run_mode": mode,
                            "assignee": assignee,
                            "pending_group_formation": planned_group_formation,
                            "progress_reason": command.progress_reason,
                        },
                        status_from=origin_status,
                        status_to=Status.DONE,
                    )
                    record_action(
                        NodeAction.TRANSITION,
                        {
                            "reason": "relay_handoff",
                            "target_node_id": target_id,
                        },
                        status_from=origin_status,
                        status_to=Status.DONE,
                    )
                    result = TaskReportResult(
                        TaskReportStatus.APPLIED,
                        target_node_id=target_id,
                        bbs_publish_pending=mode == "bbs",
                    )
        receipts[key] = {"fingerprint": digest, "result": _json_value(asdict(result))}
        graph.extend_props["_relay_report_receipts"] = receipts
        event_records[command.event_id] = {
            "fingerprint": digest,
            "receipt_key": key,
        }
        graph.extend_props["_relay_report_event_ids"] = event_records
        return result, action_events, True

    return graph_service._mutate_with_version_retry(command.task_id, mutation)
