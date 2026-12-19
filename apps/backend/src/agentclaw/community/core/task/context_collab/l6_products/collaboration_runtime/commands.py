"""Attempt-fenced task commands and lineage-aware intervention transitions."""

from copy import deepcopy

from agentclaw.community.core.errors import Forbidden
from ...errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from .task_validation import validate_task_transition, validate_finish_evidence
from .program import digest
from .proposals import validate_stage_proposal
from .interpreter import tick, new_task, reserve_dispatch, relay_budget, FINAL

_ROUTELESS_SETTLEMENT_FIELDS = {
    "attempt_id",
    "bot",
    "operation_id",
}
_ROUTELESS_SETTLEMENT_LIMIT = 100


def _routeless_settlements(instruction):
    value = instruction["settle_routeless"]
    if type(value) is not list or not 1 <= len(value) <= _ROUTELESS_SETTLEMENT_LIMIT:
        raise Invalid("routeless stop settlement list is empty or too large")
    for settlement in value:
        if (
            type(settlement) is not dict
            or set(settlement) != _ROUTELESS_SETTLEMENT_FIELDS
        ):
            raise Invalid("invalid routeless stop settlement fields")
        if any(
            type(settlement[field]) is not str or not settlement[field].strip()
            for field in _ROUTELESS_SETTLEMENT_FIELDS
        ):
            raise Invalid("routeless stop settlement requires exact identifiers")


def _settle_routeless_stops(state, settlements):
    for settlement in settlements:
        dispatch = state.dispatches.get(settlement["attempt_id"])
        if dispatch is None or dispatch["status"] != "CANCEL_PENDING":
            raise Invalid(
                "routeless stop settlement requires a cancellation-pending Task"
            )
        if settlement["bot"] not in dispatch["members"]:
            raise Invalid("routeless stop settlement names an unassigned member")
        member = dispatch["members"][settlement["bot"]]
        if member.get("route") is not None or member["status"] != "UNKNOWN":
            raise Invalid(
                "routeless stop settlement requires an unresolved routeless delivery"
            )
        if member["operation_id"] != settlement["operation_id"]:
            raise Invalid("routeless stop settlement operation does not match")
        member["status"] = "CANCELLED"
        member["stop_settlement"] = "HUMAN_SETTLED"
        state.journal.append(
            {
                "kind": "routeless_stop_settled",
                "attempt_id": dispatch["dispatch_id"],
                "bot": settlement["bot"],
                "operation_id": settlement["operation_id"],
            }
        )
        if all(
            value["status"] == "CANCELLED" for value in dispatch["members"].values()
        ):
            dispatch["status"] = "CANCELLED"


def _active(state, task_id, attempt_id, actor):
    task, dispatch = state.tasks.get(task_id), state.dispatches.get(attempt_id)
    if task is None or dispatch is None or dispatch["task_id"] != task_id:
        raise Invalid("unknown task/attempt identity")
    if (
        actor.actor.principal_type != "bot"
        or actor.actor.principal_id not in dispatch["members"]
    ):
        raise Forbidden("task command requires assigned Bot")
    stage = next(s for s in state.stages if s["id"] == task["stage_id"])
    current = stage["active_task_id"] == task_id and dispatch["attempt_no"] == max(
        d["attempt_no"] for d in state.dispatches.values() if d["task_id"] == task_id
    )
    if state.collet["stopped"] or task["status"] in {"SUPERSEDED", "CANCELLED"}:
        current = False
    return task, dispatch, stage, current


def _accepted(task):
    return [
        {
            "condition": condition,
            "passed": True,
            "reason": "deterministic artifact evidence accepted",
        }
        for condition in task["spec"]["acceptance"]
    ]


def command(
    state,
    actor,
    request_id,
    task_id,
    attempt_id,
    event,
    payload,
    *,
    evidence_valid=False,
):
    if type(request_id) is not str or not 0 < len(request_id) <= 128:
        raise Invalid("task command requires bounded request_id")
    task, dispatch, stage, current = _active(state, task_id, attempt_id, actor)
    key = digest([actor.actor.to_dict(), "command", request_id])
    fingerprint = digest([task_id, attempt_id, event, payload])
    receipt = state.receipts.get(key)
    if receipt:
        if receipt["fingerprint"] != fingerprint:
            raise Conflict("task command receipt conflict")
        return receipt["result"]
    if current:
        validate_task_transition(state, task, stage, event)
        if event == "propose_finish":
            validate_finish_evidence(payload)
    if not current:
        result = {"accepted": False, "late": True}
        state.journal.append(
            {
                "kind": "late_report",
                "task_id": task_id,
                "attempt_id": attempt_id,
                "event": event,
            }
        )
    elif event == "read_dependencies":
        return deepcopy(task["spec"]["dependencies"])
    elif event in {"propose_next", "propose_finish"}:
        if not task["spec"]["relay"] or not dispatch["payload"]["relay_grant"]:
            raise Forbidden("task has no distributed relay grant")
        if task["proposal"] is not None:
            raise Conflict("one next/finish decision is allowed per active task")
        proposal = deepcopy(payload)
        proposal["kind"] = "finish" if event == "propose_finish" else "next"
        if proposal["kind"] == "finish" and (
            not evidence_valid or not proposal.get("evidence_refs")
        ):
            raise Invalid("finish requires recorded overall artifact evidence")
        if proposal["kind"] == "next":
            stage, maximum = relay_budget(state, task["spec"]) or (None, None)
            if stage is None:
                raise Invalid("relay task has no resolvable stage budget")
            if stage >= maximum:
                raise Invalid(
                    "relay stage budget exhausted; submit propose_finish with recorded evidence"
                )
            validate_stage_proposal(proposal, {"single", "open"})
        task["proposal"] = proposal
        result = {"accepted": True}
    elif event == "report_final":
        if (
            dispatch["status"] != "RUNNING"
            or task["status"] != "RUNNING"
            or not evidence_valid
        ):
            raise Conflict(
                "completion requires active delivery and recorded artifact evidence"
            )
        artifacts = payload.get("artifacts")
        if (
            type(artifacts) is not list
            or not artifacts
            or len(artifacts) > 100
            or any(type(a) is not dict or not a.get("artifact_id") for a in artifacts)
        ):
            raise Invalid("completion requires exact verified artifact IDs")
        if (
            task["spec"]["stage_mode"] == "group"
            and actor.actor.principal_id != task["spec"]["roster"][0]
        ):
            raise Forbidden("only frozen group coordinator may submit final completion")
        task["artifacts"], task["accepted_dispatch_id"] = (
            deepcopy(artifacts),
            attempt_id,
        )
        task["revision"] += 1
        task["status"] = dispatch["status"] = stage["status"] = (
            "AWAITING_REVIEW" if task["spec"]["need_manual_review"] else "SUCCEEDED"
        )
        stage["artifacts"] = deepcopy(task["artifacts"])
        if task["status"] == "SUCCEEDED":
            stage["acceptances"] = _accepted(task)
        result = {"accepted": True, "status": task["status"]}
    elif event == "report_blocked":
        reason = payload.get("reason")
        if (
            set(payload) != {"reason"}
            or type(reason) is not str
            or not reason.strip()
            or len(reason) > 4096
            or task["status"] != "RUNNING"
            or dispatch["status"] not in {"RUNNING", "SENDING"}
        ):
            raise Invalid(
                "blocked report requires an active execution and bounded reason"
            )
        if (
            task["spec"]["stage_mode"] == "group"
            and actor.actor.principal_id != task["spec"]["roster"][0]
        ):
            raise Forbidden(
                "only frozen group coordinator may report blocked execution"
            )
        task["revision"] += 1
        task["status"] = stage["status"] = "RUN_BLOCKED"
        stage["error_msg"] = reason
        result = {"accepted": True, "status": task["status"]}
    elif event == "report_error":
        if (
            not payload.get("error_type")
            or task["status"] != "RUNNING"
            or dispatch["status"] not in {"RUNNING", "SENDING"}
        ):
            raise Invalid(
                "error report must describe a confirmed active execution failure"
            )
        if (
            task["spec"]["stage_mode"] == "group"
            and actor.actor.principal_id != task["spec"]["roster"][0]
        ):
            raise Forbidden(
                "only the group coordinator may report aggregate execution failure"
            )
        task["revision"] += 1
        dispatch["status"] = (
            "CANCEL_PENDING" if task["spec"]["stage_mode"] == "group" else "FAILED"
        )
        swarm_key = task["spec"].get("swarm_key")
        retries = (
            state.invocations[swarm_key].setdefault("failure_retries", 0)
            if swarm_key
            else 0
        )
        attempts = sum(d["task_id"] == task_id for d in state.dispatches.values())
        limits = state.snapshot["limits"]
        if (
            attempts >= limits["stage_max_attempt"]
            or len(state.dispatches) >= limits["max_total_dispatches"]
            or swarm_key
            and retries >= limits["swarm_method_max_attempt"]
        ):
            task["status"] = stage["status"] = "FAILED"
        else:
            if swarm_key:
                state.invocations[swarm_key]["failure_retries"] += 1
            reserve_dispatch(state, stage, task)
        result = {"accepted": True, "status": task["status"]}
    else:
        raise Invalid("unknown task command")
    state.receipts[key] = {"fingerprint": fingerprint, "result": result}
    tick(state)
    return result


def approve(state, stage_id, review_id, actor):
    if actor.actor.principal_type != "human":
        raise Forbidden("manual review requires an authenticated human")
    key = digest(["review", actor.actor.to_dict(), review_id])
    fingerprint = digest(stage_id)
    if key in state.receipts:
        if state.receipts[key]["fingerprint"] != fingerprint:
            raise Conflict("review receipt conflict")
        return state.receipts[key]["result"]
    stage = next((s for s in state.stages if s["id"] == stage_id), None)
    if stage is None:
        raise Invalid("unknown review Stage")
    task = state.tasks[stage["active_task_id"]]
    if task["status"] != "AWAITING_REVIEW" or stage["rollout_id"] not in {
        r["id"] for r in state.heads()
    }:
        raise Conflict("review does not target an active review gate")
    task["status"] = stage["status"] = "SUCCEEDED"
    stage["artifacts"] = deepcopy(task["artifacts"])
    stage["acceptances"] = _accepted(task)
    state.dispatches[task["accepted_dispatch_id"]]["status"] = "SUCCEEDED"
    task["revision"] += 1
    result = {"stage_rollout_id": stage_id, "revision": state.collet["revision"] + 1}
    state.receipts[key] = {"fingerprint": fingerprint, "result": result}
    tick(state)
    return result


def intervene(state, rollout_id, request_id, instruction, actor):
    key = digest(["interactive", actor.actor.to_dict(), request_id])
    fingerprint = digest([rollout_id, instruction])
    if key in state.receipts:
        if state.receipts[key]["fingerprint"] != fingerprint:
            raise Conflict("interactive receipt conflict")
        return state.receipts[key]["result"]
    rollout = next((r for r in state.heads() if r["id"] == rollout_id), None)
    if rollout is None:
        raise Conflict("intervention requires a current root head")
    if type(instruction) is not dict:
        raise Invalid("interaction requires an object command")
    kind = instruction.get("kind")
    fields = (
        {"kind", "objective", "stage_rollout_id"}
        if kind == "stage"
        else {"kind", "objective"}
        if kind == "rollout"
        else {"kind", "settle_routeless"}
        if kind == "stop"
        else {"kind"}
    )
    if set(instruction) - fields:
        raise Invalid("unknown interaction command fields")
    if kind not in {"rollout", "stage", "stop", "noop"}:
        raise Invalid("invalid typed interaction command")
    if "task_recruitment" in state.snapshot:
        if kind == "rollout":
            raise Invalid("scoped recruitment does not support whole rollout replacement")
        # Trusted ingress cannot distinguish automatic from manual revisions.
        # Count accepted revisions only, after the idempotent replay check.
        if kind == "stage" and (
            state.collet["stopped"]
            or any(
                isinstance(receipt.get("result"), dict)
                and receipt["result"].get("type") == "RE_DO"
                for receipt in state.receipts.values()
            )
        ):
            raise Invalid("task revision is unavailable or exhausted")
    if kind in {"rollout", "stage"} and (
        type(instruction.get("objective")) is not str
        or not instruction["objective"].strip()
    ):
        raise Invalid("intervention requires a nonempty objective")
    if kind == "stop" and "settle_routeless" in instruction:
        _routeless_settlements(instruction)
    if kind == "rollout":
        if (
            len(state.rollouts)
            >= state.snapshot["limits"]["max_total_rollout_revisions"]
        ):
            raise Invalid("rollout revision budget exhausted")
        successor = {
            "id": 0,
            "root_rollout_id": rollout["root_rollout_id"],
            "generation": rollout["generation"] + 1,
            "predecessor_id": rollout_id,
            "content": instruction["objective"],
            "status": "CREATED",
            "ordinal": len(state.rollouts) + 1,
        }
        successor["id"] = state.allocate_rollout(successor)
        state.rollouts.append(successor)
        rollout["status"] = "SUPERSEDED"
        targets = [s for s in state.stages if s["rollout_id"] == rollout_id]
    elif kind == "stage":
        target = next(
            (
                s
                for s in state.stages
                if s["id"] == instruction.get("stage_rollout_id")
                and s["rollout_id"] == rollout_id
            ),
            None,
        )
        if target is None:
            raise Invalid("Stage intervention target does not belong to rollout")
        targets = [target]
        # Invalidate exactly the dependency closure, preserving unrelated branches.
        changed = True
        while changed:
            changed = False
            tasks = {s["active_task_id"] for s in targets}
            for stage in state.stages:
                if (
                    stage["rollout_id"] == rollout_id
                    and stage not in targets
                    and any(
                        d["task_id"] in tasks
                        for d in state.tasks[stage["active_task_id"]]["spec"][
                            "dependencies"
                        ]
                    )
                ):
                    targets.append(stage)
                    changed = True
    elif kind == "stop":
        state.collet["stopped"], state.collet["status"] = True, "CANCELLED"
        targets = list(state.stages)
        for root in state.heads():
            root["status"] = "CANCELLED"
    else:
        targets = []
    obsolete_prefixes = []
    discarded_stages = set()
    if kind == "stage":
        swarm_key = state.tasks[target["active_task_id"]]["spec"].get("swarm_key")
        planner = state.invocations.get(swarm_key, {})
        if planner.get("node", {}).get("params", {}).get("planner") in {
            "agent",
            "current_worker",
        }:
            plans = planner.get("plans", [])
            position = next(
                (
                    i
                    for i, plan in enumerate(plans)
                    if target["node_key"].startswith(plan["key"] + "/")
                ),
                None,
            )
            if position is None:
                raise Invalid("dynamic Stage is not in its planner history")
            obsolete_prefixes = [p["key"] for p in plans[position + 1 :]]
            planner["plans"] = plans[: position + 1]
            planner["finished"], planner["pending_finish"] = False, None
            if planner.get("op"):
                state.journal.append(
                    {"kind": "plan_invalidated", "operation_id": planner["op"]["id"]}
                )
                planner["op"] = None
            discarded_stages = {
                s["id"]
                for s in targets[1:]
                if any(
                    s["node_key"].startswith(prefix + "/")
                    for prefix in obsolete_prefixes
                )
            }
    for stage in targets:
        task = state.tasks[stage["active_task_id"]]
        task["status"] = "CANCELLED" if kind == "stop" else "SUPERSEDED"
        task["revision"] += 1
        for dispatch in state.dispatches.values():
            if (
                dispatch["task_id"] == task["task_id"]
                and dispatch["status"] not in FINAL
            ):
                dispatch["status"] = "CANCEL_PENDING"
        if kind == "stage":
            if stage["id"] in discarded_stages:
                stage["status"] = "SUPERSEDED"
                continue
            spec = deepcopy(task["spec"])
            if stage is targets[0]:
                spec["objective"] = instruction["objective"]
            # Already-consumed dependent evidence cannot be silently reused.
            if stage is not targets[0]:
                stage["status"] = "BLOCKED"
                state.invocations["deferred/" + str(stage["id"])] = {
                    "status": "BLOCKED",
                    "stage_id": stage["id"],
                    "spec": spec,
                    "predecessor": task["task_id"],
                }
                state.journal.append(
                    {"kind": "dependency_invalidated", "stage_id": stage["id"]}
                )
                continue
            new_task(state, stage, spec, task["task_id"])
        else:
            stage["status"] = task["status"]
    if kind == "stage":
        # Re-evaluate combinators that materialized the affected Stage, keeping IDs.
        for name, record in state.invocations.items():
            if name.startswith(f"{rollout_id}:"):
                if any(
                    name == prefix or name.startswith(prefix + "/")
                    for prefix in obsolete_prefixes
                ):
                    record["status"] = "SUPERSEDED"
                else:
                    record["status"] = "RUNNING"
    if kind in {"rollout", "stop"}:
        prefixes = (
            tuple(str(r["id"]) + ":" for r in state.rollouts)
            if kind == "stop"
            else (str(rollout_id) + ":",)
        )
        for name, record in state.invocations.items():
            if name.startswith(prefixes):
                record["status"] = "SUPERSEDED"
    if kind == "stop" and "settle_routeless" in instruction:
        _settle_routeless_stops(state, instruction["settle_routeless"])

    result = {
        "type": "SHUTDOWN"
        if kind == "stop"
        else "DO_NOTHING"
        if kind == "noop"
        else "RE_DO",
        "message": "协作干预已记录",
    }
    state.receipts[key] = {"fingerprint": fingerprint, "result": result}
    tick(state)
    return result
