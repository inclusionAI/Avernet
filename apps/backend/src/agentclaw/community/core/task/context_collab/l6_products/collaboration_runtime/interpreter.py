"""Deterministic bounded interpreter. All external effects are durable intents."""

from copy import deepcopy
from uuid import uuid4
import time

from ...errors import ContextCollabValidationError as Invalid
from ...l4_context_primitives.task_handoff import TaskHandoffPayload, SkillBinding
from .program import canonical, digest, rollout_width
from .state import RuntimeState
from .registry import MethodExecutorRegistry
from .proposals import validate_stage_proposal

FINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "SUPERSEDED"}


def _roster(value):
    if (
        type(value) is not list
        or not 0 < len(value) <= 100
        or any(type(v) is not str or not v.strip() for v in value)
        or len(set(value)) != len(value)
    ):
        raise Invalid("host returned invalid participant set")
    return value


def invocation(state, key, node, frame):
    if key not in state.invocations:
        state.invocations[key] = {
            "node": deepcopy(node),
            "frame": deepcopy(frame),
            "status": "CREATED",
            "result": [],
            "op": None,
        }
    return state.invocations[key]


def enqueue(record, kind, payload):
    if record.get("op") is None:
        record["op"] = {
            "id": uuid4().hex,
            "kind": kind,
            "payload": payload,
            "status": "RESERVED",
            "fence": 0,
            "started": 0,
        }


def completed(record, result):
    record["status"], record["result"] = "SUCCEEDED", deepcopy(result)


def failed(record, reason):
    record["status"], record["error_msg"] = "FAILED", reason


def tick(state: RuntimeState):
    limits = state.snapshot["limits"]
    if state.collet["stopped"]:
        return
    if time.time() > state.snapshot["deadline"]:
        state.collet["stopped"], state.collet["status"] = True, "FAILED"
        for rollout in state.heads():
            if rollout["status"] not in FINAL:
                rollout["status"] = "FAILED"
                rollout["error_msg"] = "deadline_exhausted"
                failed(
                    state.invocations.setdefault(f"{rollout['id']}:root", {}),
                    "deadline_exhausted",
                )
                state.journal.append(
                    {
                        "kind": "rollout_failed",
                        "rollout_id": rollout["id"],
                        "reason": "deadline_exhausted",
                    }
                )
        for task in state.tasks.values():
            if task["status"] not in FINAL:
                task["status"] = "CANCELLED"
        for dispatch in state.dispatches.values():
            if dispatch["status"] not in FINAL:
                dispatch["status"] = "CANCEL_PENDING"
        state.journal.append({"kind": "deadline_exhausted"})
        return
    for pending in list(state.invocations.values()):
        if pending.get("status") != "BLOCKED" or "stage_id" not in pending:
            continue
        spec = deepcopy(pending["spec"])
        replacements = []
        for dependency in spec["dependencies"]:
            stage = next(
                s for s in state.stages if s["id"] == dependency["stage_rollout_id"]
            )
            task = state.tasks[stage["active_task_id"]]
            if task["status"] != "SUCCEEDED":
                break
            replacements.append(
                {
                    "task_id": task["task_id"],
                    "stage_rollout_id": stage["id"],
                    "accepted_attempt_id": task["accepted_dispatch_id"],
                    "artifact_refs": task["artifacts"],
                }
            )
        else:
            stage = next(s for s in state.stages if s["id"] == pending["stage_id"])
            spec["dependencies"] = replacements
            new_task(state, stage, spec, pending["predecessor"])
            pending["status"] = "SUCCEEDED"
    for rollout in state.heads():
        frame = {
            "objective": rollout["content"],
            "participants": [],
            "dependencies": [],
            "root_id": rollout["root_rollout_id"],
            "rollout_id": rollout["id"],
            "relay": False,
        }
        recruitment = state.snapshot.get("task_recruitment", {})
        if "initial_target_uuid" in recruitment and rollout["id"] == frame["root_id"]:
            frame["initial_target_uuid"] = recruitment["initial_target_uuid"]
        if "initial_search_query" in recruitment and rollout["id"] == frame["root_id"]:
            frame["initial_search_query"] = recruitment["initial_search_query"]
        record = invocation(
            state, f"{rollout['id']}:root", state.snapshot["body"], frame
        )
        evaluate(state, f"{rollout['id']}:root", record)
        if record["status"] == "FAILED" and rollout["status"] != "FAILED":
            reason = record.setdefault("error_msg", "execution_failed")
            state.journal.append(
                {
                    "kind": "rollout_failed",
                    "rollout_id": rollout["id"],
                    "reason": reason,
                }
            )
        rollout["status"] = record["status"]
        rollout["error_msg"] = record.get("error_msg", "")
    statuses = {r["status"] for r in state.heads()}
    if statuses <= FINAL:
        state.collet["status"] = "SUCCEEDED" if statuses == {"SUCCEEDED"} else "FAILED"
    elif any(
        d["status"] == "DELIVERY_UNKNOWN" for d in state.dispatches.values()
    ) or any(
        v.get("op", {}).get("status") == "UNKNOWN"
        for v in state.invocations.values()
        if v.get("op")
    ):
        state.collet["status"] = "BLOCKED"
    else:
        state.collet["status"] = "RUNNING"
    if (
        len(state.stages) > limits["max_stage_count"]
        or len(state.dispatches) > limits["max_total_dispatches"]
    ):
        raise Invalid("global collaboration execution budget exceeded")


def evaluate(state, key, record):
    if record["status"] in FINAL:
        return
    record["status"] = "RUNNING"
    record.pop("error_msg", None)
    EXECUTORS.execute(state, key, record)


def composite(state, key, record):
    node, frame = record["node"], record["frame"]
    method, params = node["method"], node["params"]
    children = node["args"]
    if method == "multi_rollout":
        children = children * rollout_width(node)
    elif method == "map":
        children = children * len(params["items"])
    results, child_frame, terminal = [], deepcopy(frame), True
    # Only the original HandOff sequence's leading open receives this grant.
    # Never copy it into the swarm frame used to build successor proposals.
    if "initial_target_uuid" in child_frame:
        if method != "sequence" or not children or children[0]["method"] != "open":
            raise Invalid("targeted recruitment requires a leading open")
    if "initial_search_query" in child_frame:
        if method != "sequence" or not children or children[0]["method"] != "open":
            raise Invalid("initial search query requires a leading open")
    active = 0
    for index, child in enumerate(children):
        child_key = key + f"/{index}"
        if method == "map":
            child_frame = {
                **frame,
                "item": params["items"][index],
                "objective": canonical(params["items"][index]),
            }
            if (
                child_key not in state.invocations
                and active >= params["max_concurrency"]
            ):
                terminal = False
                continue
        current = invocation(state, child_key, child, child_frame)
        child_frame.pop("initial_target_uuid", None)
        child_frame.pop("initial_search_query", None)
        evaluate(state, child_key, current)
        if current["status"] == "FAILED":
            failed(record, current.get("error_msg", "child_execution_failed"))
            return
        if current["status"] != "SUCCEEDED":
            terminal = False
            active += 1
            if method == "sequence":
                break
        else:
            results.extend(current["result"])
            if method == "sequence":
                if child["method"] == "open":
                    child_frame["participants"] = current["participants"]
                else:
                    child_frame["dependencies"] = deepcopy(current["result"])
    if terminal:
        completed(record, results)
    return


def recruit(state, key, record):
    if "participants" in record:
        completed(record, [])
    else:
        frame = record["frame"]
        payload = {
            **record["node"]["params"],
            "objective": frame["objective"],
            "namespace": key,
        }
        if "initial_target_uuid" in frame:
            payload["target_bot"] = frame["initial_target_uuid"]
        if "initial_search_query" in frame:
            payload["search_query"] = frame["initial_search_query"]
        enqueue(record, "recruit", payload)


def stage_method(state, key, record):
    node, frame = record["node"], record["frame"]
    method, params = node["method"], node["params"]
    if method not in {"single", "group"}:
        raise Invalid("unregistered execution method")
    participants = record.get("participants", frame.get("participants", []))
    if not participants:
        candidates = params.get("candidates", [])
        if len(candidates) == 1:
            participants = record["participants"] = candidates
        else:
            enqueue(
                record,
                "select",
                {
                    "candidates": candidates,
                    "objective": frame["objective"],
                    "namespace": key,
                },
            )
            return
    _roster(participants)
    if (
        method == "group"
        and params.get("completion") == "quorum"
        and params.get("quorum", 0) > len(participants)
    ):
        raise Invalid("group quorum exceeds admitted roster")
    if method == "group" and "group" not in record:
        enqueue(
            record, "group", {"participants": participants, "namespace": key, **params}
        )
        return
    groups = [participants] if method == "group" else [[v] for v in participants]
    stages = []
    for index, roster in enumerate(groups):
        node_key = key + f"/task/{index}"
        stage = next((v for v in state.stages if v["node_key"] == node_key), None)
        if stage is None:
            objective = params.get("objective", frame["objective"])
            if objective == {"ref": "item"}:
                objective = canonical(frame["item"])
            if type(objective) is not str or not objective.strip():
                raise Invalid("Task objective must be nonempty text")
            stage = {
                "id": 0,
                "node_key": node_key,
                "rollout_id": frame["rollout_id"],
                "name": params.get("name", node_key)[-256:],
                "status": "CREATED",
                "active_task_id": "",
                "assignee_type": "",
                "assignee_uuid": "",
                "session_id": "",
                "input": "",
                "acceptances": [],
                "artifacts": [],
                "error_msg": "",
            }
            stage["id"] = state.allocate_stage(stage)
            state.stages.append(stage)
            spec = {
                "objective": objective,
                "acceptance": params.get("acceptance", ["完成目标并提交可验证产物"]),
                "dependencies": frame["dependencies"],
                "roster": roster,
                "need_manual_review": params.get("need_manual_review", False),
                "relay": frame.get("relay", False),
                "stage_mode": method,
                "group": record.get("group"),
                "swarm_key": frame.get("swarm_key"),
                "constraints": {
                    "namespace": node_key,
                    "completion": params.get("completion", "all"),
                    "quorum": params.get("quorum"),
                },
            }
            new_task(state, stage, spec)
        stages.append(stage)
    if any(s["status"] in {"BLOCKED", "RUN_BLOCKED"} for s in stages):
        record["status"] = "RUN_BLOCKED"
        return
    tasks = [state.tasks[s["active_task_id"]] for s in stages]
    if all(t["status"] == "SUCCEEDED" for t in tasks):
        completed(
            record,
            [
                {
                    "task_id": t["task_id"],
                    "stage_rollout_id": t["stage_id"],
                    "accepted_attempt_id": t["accepted_dispatch_id"],
                    "artifact_refs": t["artifacts"],
                }
                for t in tasks
            ],
        )
    elif any(t["status"] == "FAILED" for t in tasks):
        failed(record, "task_execution_failed")


def new_task(state, stage, spec, predecessor=None):
    if (
        sum(t["stage_id"] == stage["id"] for t in state.tasks.values())
        >= state.snapshot["limits"]["max_task_revisions_per_stage"]
    ):
        raise Invalid("Stage task revision budget exhausted")
    identity = "task_" + uuid4().hex
    task = {
        "schema": "context-collab/task@2",
        "task_id": identity,
        "stage_id": stage["id"],
        "rollout_id": stage["rollout_id"],
        "predecessor_task_id": predecessor,
        "revision": 1,
        "status": "CREATED",
        "spec": deepcopy(spec),
        "spec_digest": digest(spec),
        "artifacts": [],
        "accepted_dispatch_id": None,
        "proposal": None,
    }
    state.tasks[identity] = task
    stage["active_task_id"], stage["input"] = identity, task["spec"]["objective"]
    stage["status"] = "RUNNING"
    stage["error_msg"] = ""
    stage["acceptances"], stage["artifacts"] = [], []
    # A Stage row records the frozen task coordinator and, for group work, the
    # already-created shared session. Direct single-Bot session routes are
    # attached by the worker only after a real provider result returns.
    stage["assignee_type"], stage["assignee_uuid"] = "bot", task["spec"]["roster"][0]
    if task["spec"]["group"] is not None:
        stage["session_id"] = task["spec"]["group"]["session_id"]
    reserve_dispatch(state, stage, task)
    return task


def relay_budget(state, spec):
    if not spec.get("relay") or not spec.get("swarm_key"):
        return None
    record = state.invocations.get(spec["swarm_key"])
    if record is None:
        raise Invalid("relay stage budget invocation is missing")
    maximum = record["node"]["params"].get("max_stages")
    plan_count = len(record.get("plans", []))
    if (
        type(maximum) is not int
        or not 1 <= maximum <= 100
        or not 1 <= plan_count <= maximum
    ):
        raise Invalid("relay stage budget is corrupt")
    return plan_count, maximum


def reserve_dispatch(state, stage, task):
    previous = [v for v in state.dispatches.values() if v["task_id"] == task["task_id"]]
    limits, spec = state.snapshot["limits"], task["spec"]
    if (
        len(previous) >= limits["stage_max_attempt"]
        or len(state.dispatches) >= limits["max_total_dispatches"]
    ):
        task["status"] = stage["status"] = "FAILED"
        return
    attempt = uuid4().hex
    skills = [
        SkillBinding.from_dict(v)
        for v in state.snapshot["skills"]
        if spec["relay"] or v["operation"] != "plan_next"
    ]
    rollout = next(r for r in state.rollouts if r["id"] == stage["rollout_id"])
    budget = relay_budget(state, spec)
    if spec["relay"] and budget is None:
        raise Invalid("relay task requires a resolvable stage budget")
    relay_stage, max_relay_stages = budget if budget else (None, None)
    payload = TaskHandoffPayload(
        task["task_id"],
        attempt,
        task["revision"],
        canonical(
            {
                "collet_id": state.collet["id"],
                "rollout_id": stage["rollout_id"],
                "stage_rollout_id": stage["id"],
                "root_rollout_id": rollout["root_rollout_id"],
                "node_key": stage["node_key"],
            }
        ),
        canonical(
            {
                k: spec[k]
                for k in (
                    "objective",
                    "acceptance",
                    "constraints",
                    "need_manual_review",
                )
            }
        ),
        canonical(spec["dependencies"]),
        tuple(skills),
        canonical(
            {
                "roster": spec["roster"],
                "deadline": state.snapshot["deadline"],
                "remaining_budget": limits["max_total_dispatches"]
                - len(state.dispatches),
                "group": spec["group"],
                "namespace": task["task_id"] + "/" + attempt,
            }
        ),
        canonical(
            {
                "allowed_selection": ["single", "open"],
                "relay_stage": relay_stage,
                "max_relay_stages": max_relay_stages,
            }
        )
        if spec["relay"]
        else None,
    )
    body = payload.to_dict()
    state.dispatches[attempt] = {
        "dispatch_id": attempt,
        "task_id": task["task_id"],
        "stage_id": stage["id"],
        "rollout_id": stage["rollout_id"],
        "attempt_no": len(previous) + 1,
        "status": "RESERVED",
        "payload": body,
        "instruction": payload.render(),
        "fence": 0,
        "members": {
            bot: {
                "status": "RESERVED",
                "route": None,
                "operation_id": uuid4().hex,
                "fence": 0,
                "started": 0,
            }
            for bot in spec["roster"]
        },
        "error": "",
    }
    task["status"] = "RUNNING"


def swarm(state, key, record):
    p, frame = record["node"]["params"], record["frame"]
    planner = p["planner"]
    version = record["node"]["version"]
    if version not in {"1", "2"}:
        raise Invalid("unsupported swarm method version")
    if planner == "static_dag":
        pending, results = False, []
        for spec in p["stages" if version == "2" else "workflow"]["stages"]:
            dependencies = [
                state.invocations.get(key + "/" + name) for name in spec["depends_on"]
            ]
            if any(v is None or v["status"] != "SUCCEEDED" for v in dependencies):
                if any(v and v["status"] == "FAILED" for v in dependencies):
                    failed(record, "dependency_execution_failed")
                    return
                pending = True
                continue
            stage_key = key + "/" + spec["name"]
            node = p.get(
                "stage_body",
                {
                    "method": "single",
                    "args": [],
                    "params": {
                        k: v for k, v in spec.items() if k not in {"depends_on", "name"}
                    },
                },
            )
            child = invocation(
                state,
                stage_key,
                node,
                {
                    **frame,
                    "objective": spec.get(
                        "objective", frame["objective"] + "\nStage: " + spec["name"]
                    ),
                    "dependencies": [v for dep in dependencies for v in dep["result"]],
                    "swarm_key": key,
                },
            )
            evaluate(state, stage_key, child)
            if child["status"] == "FAILED":
                failed(record, child.get("error_msg", "child_execution_failed"))
                return
            pending |= child["status"] != "SUCCEEDED"
            results.extend(child["result"])
        if not pending:
            completed(record, results)
        return
    plans = record.setdefault("plans", [])
    results = []
    for index, plan in enumerate(plans):
        plan_key = plan["key"]
        child = invocation(state, plan_key, plan["node"], plan["frame"])
        evaluate(state, plan_key, child)
        if child["status"] == "FAILED":
            failed(record, child.get("error_msg", "child_execution_failed"))
            return
        if child["status"] != "SUCCEEDED":
            return
        results.extend(child["result"])
    if record.get("pending_finish"):
        enqueue(
            record,
            "verify",
            {
                "event": "overall_finish",
                "evidence": record["pending_finish"],
                "previous_results": results,
                "objective": frame["objective"],
            },
        )
        return
    if record.get("finished"):
        completed(record, results)
        return
    stage_budget_exhausted = len(plans) >= p["max_stages"]
    if stage_budget_exhausted and planner == "agent":
        failed(record, "swarm_stage_budget_exhausted")
        return
    if planner == "agent":
        enqueue(
            record,
            "plan",
            {
                "objective": frame["objective"],
                "previous_results": results,
                "stage_mode": p.get("stage_mode", "single"),
                "namespace": key,
            },
        )
    elif not plans:
        if len(frame["participants"]) != 1:
            raise Invalid("distributed first stage requires exactly one admitted Bot")
        append_plan(
            record,
            {
                "objective": frame["objective"],
                "acceptance": ["完成本棒任务并提交下一棒或终止提案"],
                "mode": "single",
                "participants": frame["participants"],
            },
            key,
            True,
            results,
        )
    else:
        last = state.invocations[plans[-1]["key"]]
        last_task = state.tasks[last["result"][0]["task_id"]]
        proposal = last_task.get("proposal")
        if proposal:
            if proposal["kind"] == "finish":
                record["finished"] = True
            elif stage_budget_exhausted:
                failed(record, "relay_stage_budget_exhausted")
                return
            else:
                append_plan(record, proposal, key, True, results)
        elif stage_budget_exhausted:
            failed(record, "relay_finish_missing_at_stage_limit")
            return


def append_plan(record, proposal, key, relay=False, dependencies=None):
    p, frame = record["node"]["params"], record["frame"]
    modes = p.get("stage_mode", "single")
    modes = [modes] if type(modes) is str else modes
    if proposal.get("kind") == "finish":
        if not proposal.get("evidence_refs"):
            raise Invalid("finish requires evidence")
        record["finished"] = True
        return
    validate_stage_proposal(proposal, modes)
    mode, objective, acceptance = (
        proposal["mode"],
        proposal["objective"],
        proposal["acceptance"],
    )
    roster = proposal.get("participants", [])
    params = {"objective": objective, "acceptance": acceptance}
    if "candidates" in proposal:
        params["candidates"] = proposal["candidates"]
    node = {
        "method": "group" if mode == "group" else "single",
        "args": [],
        "params": params,
    }
    if mode == "open":
        node = {
            "method": "sequence",
            "args": [
                {
                    "method": "open",
                    "args": [],
                    "params": {"min_participants": 1, "max_participants": 1},
                },
                node,
            ],
            "params": {},
        }
    sequence = record.get("plan_sequence", 0)
    record["plan_sequence"] = sequence + 1
    record["plans"].append(
        {
            "key": key + f"/stage/{sequence}",
            "node": node,
            "frame": {
                **frame,
                "objective": objective,
                "participants": roster,
                "dependencies": dependencies or [],
                "relay": relay,
                "swarm_key": key,
            },
        }
    )


EXECUTORS = MethodExecutorRegistry(
    {
        "sequence": composite,
        "parallel": composite,
        "multi_rollout": composite,
        "map": composite,
        "open": recruit,
        "single": stage_method,
        "group": stage_method,
        "swarm": swarm,
    }
)
