"""Strict DSL -> L5 IR compiler; rejects invalid topology before business writes."""

from copy import deepcopy

from ...errors import ContextCollabValidationError as Invalid
from ...l5_methods.collaboration_runtime.program import Program, canonical, digest
from .parser import parse

_PARAMETERS = {
    "multi_rollout": {"max_rollout_num", "initial_rollout_num"},
    "sequence": set(),
    "parallel": set(),
    "map": {"items", "max_items", "max_concurrency"},
    "open": {"min_participants", "max_participants"},
    "single": {"candidates", "objective", "acceptance", "need_manual_review"},
    "group": {"completion", "quorum", "max_rounds", "objective", "acceptance"},
    "swarm": {"planner", "stage_mode", "stage_body", "workflow", "max_stages"},
}


def integer(value, low, high, label):
    if type(value) is not int or not low <= value <= high:
        raise Invalid(f"{label} must be an integer in {low}..{high}")
    return value


def compile_program(
    source: str, bindings: dict, parameters: dict | None = None
) -> Program:
    if (
        type(bindings) is not dict
        or parameters is not None
        and type(parameters) is not dict
    ):
        raise Invalid("bindings and template parameters must be mappings")
    environment = {"bindings": deepcopy(bindings), **(parameters or {})}
    if len(canonical([bindings, parameters]).encode()) > 65535:
        raise Invalid("DSL compilation inputs exceed byte budget")
    used = set()
    resolved_nodes = 0

    def resolve(value, depth=0):
        nonlocal resolved_nodes
        resolved_nodes += 1
        if depth > 24 or resolved_nodes > 10000:
            raise Invalid("DSL input expansion exceeds nesting/node budget")
        if type(value) is list:
            return [resolve(v, depth + 1) for v in value]
        if type(value) is dict:
            if set(value) == {"ref"}:
                path = value["ref"].split(".")
                if path[0] == "item":
                    if len(path) != 1:
                        raise Invalid(
                            "map item supports only the declared item binding"
                        )
                    return value
                cursor = environment
                for key in path:
                    if type(cursor) is not dict or key not in cursor:
                        raise Invalid("unbound DSL reference")
                    cursor = cursor[key]
                if path[0] == "bindings" and len(path) > 1:
                    used.add(path[1])
                return deepcopy(cursor)
            return {key: resolve(v, depth + 1) for key, v in value.items()}
        return value

    root = resolve(parse(source))
    capabilities = {
        "dispatch",
        "skills",
        "verify",
        "schedule",
        "task_commands",
        "cancel",
        "reconcile",
        "messages",
    }

    def check(node, path="root", participants=False, item=False):
        if type(node) is not dict or set(node) != {"method", "args", "params"}:
            raise Invalid("method expression required")
        method, args, p = node["method"], node["args"], node["params"]
        if type(method) is not str or type(args) is not list or type(p) is not dict:
            raise Invalid("invalid method expression fields")
        if method not in _PARAMETERS or set(p) - _PARAMETERS[method]:
            raise Invalid("unknown DSL method/parameter")
        node["node_key"], node["version"] = path, "1"
        count, output = 1, "results"
        if method in {"sequence", "parallel"}:
            if not 1 <= len(args) <= 32:
                raise Invalid("composition requires 1..32 children")
            count = 0
            for index, child in enumerate(args):
                n, kind = check(child, f"{path}.{index}", participants, item)
                count += n
                if method == "sequence" and kind != "participants":
                    # Participant context survives processing steps, but result
                    # values are not implicitly converted to participant sets.
                    pass
                elif method == "sequence":
                    participants = child["params"].get("max_participants", participants)
                output = kind if method == "sequence" else "results"
        elif method in {"multi_rollout", "map"}:
            if len(args) != 1:
                raise Invalid("fanout requires one body")
            if method == "multi_rollout":
                width = integer(
                    p.setdefault("max_rollout_num", 5), 1, 32, "max_rollout_num"
                )
                width = integer(
                    p.setdefault("initial_rollout_num", width),
                    1,
                    width,
                    "initial_rollout_num",
                )
            else:
                width = integer(p.get("max_items"), 1, 100, "max_items")
                integer(p.get("max_concurrency"), 1, width, "max_concurrency")
                if type(p.get("items")) is not list or len(p["items"]) > width:
                    raise Invalid("map requires a bounded input list")
                width = len(p["items"])
            count = (
                width * check(args[0], path + ".body", participants, method == "map")[0]
            )
        else:
            if args:
                raise Invalid("leaf methods accept named parameters only")
            if method == "open":
                high = integer(p.get("max_participants"), 1, 100, "max_participants")
                integer(p.get("min_participants"), 1, high, "min_participants")
                capabilities.add("recruit")
                count, output = 0, "participants"
            elif method == "group":
                if not participants:
                    raise Invalid("group requires preceding open ParticipantSet")
                capabilities.add("group")
                if type(p.setdefault("completion", "all")) is not str or p[
                    "completion"
                ] not in {"all", "quorum"}:
                    raise Invalid("invalid group completion")
                if p["completion"] == "quorum":
                    integer(p.get("quorum"), 1, 100, "quorum")
                elif "quorum" in p:
                    raise Invalid("quorum is not valid for all completion")
                integer(p.setdefault("max_rounds", 10), 1, 100, "max_rounds")
            elif method == "single":
                count = int(participants) if participants else 1
                if "objective" in p and type(p["objective"]) is dict and not item:
                    raise Invalid("item reference outside map")
                if not participants and not p.get("candidates"):
                    capabilities.add("select")
                if "candidates" in p:
                    validate_roster(p["candidates"])
                if (
                    "need_manual_review" in p
                    and type(p["need_manual_review"]) is not bool
                ):
                    raise Invalid("need_manual_review must be boolean")
            elif method == "swarm":
                planner = p.get("planner")
                if type(planner) is not str or planner not in {
                    "static_dag",
                    "agent",
                    "current_worker",
                }:
                    raise Invalid("invalid swarm planner")
                if "stage_body" in p and "stage_mode" in p:
                    raise Invalid("stage_body and stage_mode are mutually exclusive")
                modes = p.get("stage_mode", "single")
                modes = [modes] if type(modes) is str else modes
                allowed = (
                    {"single"}
                    if planner == "static_dag"
                    else {"single", "open"}
                    if planner == "current_worker"
                    else {"single", "group", "open"}
                )
                if (
                    type(modes) is not list
                    or not modes
                    or any(type(v) is not str or v not in allowed for v in modes)
                ):
                    raise Invalid("invalid swarm stage_mode")
                p["stage_mode"] = modes if len(modes) > 1 else modes[0]
                if planner == "current_worker" and participants != 1:
                    raise Invalid(
                        "current_worker requires exactly one preceding open participant"
                    )
                if "single" in modes:
                    capabilities.add("select")
                if planner == "agent":
                    capabilities.add("plan")
                if planner == "current_worker":
                    capabilities.add("plan_next")
                capabilities.update({"recruit"} if "open" in modes else set())
                capabilities.update({"group"} if "group" in modes else set())
                count = integer(p.setdefault("max_stages", 100), 1, 100, "max_stages")
                if planner == "static_dag":
                    count = validate_workflow(p.get("workflow"))
                elif "workflow" in p:
                    raise Invalid("dynamic swarm cannot carry a static workflow")
                if "stage_body" in p:
                    if planner != "static_dag":
                        raise Invalid(
                            "dynamic swarm stage_body is not supported; use typed stage modes"
                        )
                    count *= check(p["stage_body"], path + ".stage", False, item)[0]
            if method in {"single", "group"}:
                if "objective" in p and not (
                    type(p["objective"]) is str
                    and p["objective"].strip()
                    and len(p["objective"]) <= 262144
                    or item
                    and p["objective"] == {"ref": "item"}
                ):
                    raise Invalid("objective must be bounded nonempty text or map item")
                if "acceptance" in p and (
                    type(p["acceptance"]) is not list
                    or not 1 <= len(p["acceptance"]) <= 100
                    or any(
                        type(v) is not str or not v.strip() or len(v) > 4096
                        for v in p["acceptance"]
                    )
                ):
                    raise Invalid("acceptance requires bounded nonempty strings")
        if count > 1000:
            raise Invalid("DSL expanded Stage budget exceeded")
        node["input_mapping"] = (
            "goal+participants" if participants else "goal+previous_results"
        )
        return count, output

    count, _ = check(root)
    if set(bindings) - used:
        raise Invalid("unused DSL input bindings")
    return Program(canonical(root), digest(root), tuple(sorted(capabilities)), count)


def validate_roster(value):
    if (
        type(value) is not list
        or not 0 < len(value) <= 100
        or any(type(v) is not str or not v.strip() or len(v) > 256 for v in value)
        or len(set(value)) != len(value)
    ):
        raise Invalid("participants/candidates must be unique bounded Bot IDs")


def validate_workflow(value):
    if (
        type(value) is not dict
        or set(value) != {"stages"}
        or type(value["stages"]) is not list
        or not 0 < len(value["stages"]) <= 100
    ):
        raise Invalid("static swarm requires workflow.stages")
    deps = {}
    for stage in value["stages"]:
        if (
            type(stage) is not dict
            or set(stage)
            - {
                "name",
                "objective",
                "candidates",
                "depends_on",
                "acceptance",
                "need_manual_review",
            }
            or not {"name", "candidates", "depends_on", "acceptance"} <= set(stage)
        ):
            raise Invalid("invalid workflow Stage")
        name = stage["name"]
        if type(name) is not str or not name.strip() or len(name) > 256 or name in deps:
            raise Invalid("invalid/duplicate Stage name")
        validate_roster(stage["candidates"])
        dependencies, acceptance = stage["depends_on"], stage["acceptance"]
        if (
            type(dependencies) is not list
            or any(type(v) is not str for v in dependencies)
            or len(set(dependencies)) != len(dependencies)
        ):
            raise Invalid("invalid Stage dependencies")
        if (
            type(acceptance) is not list
            or not acceptance
            or any(type(v) is not str or not v.strip() for v in acceptance)
        ):
            raise Invalid("Stage acceptance is required")
        if "objective" in stage and (
            type(stage["objective"]) is not str
            or not stage["objective"].strip()
            or len(stage["objective"]) > 262144
        ):
            raise Invalid("invalid workflow objective")
        if type(stage.get("need_manual_review", False)) is not bool:
            raise Invalid("invalid manual review flag")
        deps[name] = set(dependencies)
    names = set(deps)
    if any(not d <= names or n in d for n, d in deps.items()):
        raise Invalid("unknown/self dependency")
    done = set()
    while deps:
        ready = {n for n, d in deps.items() if d <= done}
        if not ready:
            raise Invalid("cyclic workflow")
        done |= ready
        deps = {n: d for n, d in deps.items() if n not in ready}
    return len(names)
