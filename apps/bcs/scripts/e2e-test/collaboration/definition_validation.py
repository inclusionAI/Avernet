"""Validate workflow authoring inputs through the live HTTP endpoint."""
import json

from fixed_loop_story import bot_node, definition as loop_definition

MACHINE = "runtime.state_machine"
NODES = MACHINE + ".nodes"
DRAFT = NODES + ".draft"
LOOP = NODES + ".cycle.loop"
DELETE = object()


def workflow():
    nodes = {
        "draft": {**bot_node("Draft"), "transitions": {"complete": {"targets": ["publish"]}}},
        "publish": {**bot_node("Publish"), "final_output": True},
    }
    return {
        "name": "Release",
        "participants": {"worker": {"display_name": "Editor", "required": True}},
        "runtime": {"kind": "state_machine", "state_machine": {
            "version": 1, "graph_mode": "acyclic", "nodes": nodes,
        }},
    }


def change(doc, path, value):
    parent = doc
    *parts, field = path.split(".")
    for part in parts:
        parent = parent.setdefault(part, {})
    if value is DELETE:
        del parent[field]
    else:
        parent[field] = value
    return doc


def shape_cases():
    for field in ("id", "version", "api_version"):
        yield field, "server-owned", "FORBIDDEN_AUTHORING_FIELD"
    for path in ("name", "participants"):
        yield path, " " if path == "name" else {}, "REQUIRED"
    for path in ("participants.bad binding", NODES + ".bad node", DRAFT + ".transitions.bad outcome"):
        yield path, {}, "FORMAT"
    for path in ("typo", "participants.worker.bot_id", "runtime.mode", MACHINE + ".unexpected",
                 MACHINE + ".projection.visible", MACHINE + ".defaults.retries",
                 MACHINE + ".human_input_channel.channel", MACHINE + ".human_input_channel.fixed_group.id",
                 DRAFT + ".task", DRAFT + ".assignee.id", DRAFT + ".notification.enabled",
                 DRAFT + ".transitions.complete.target"):
        yield path, True, "UNKNOWN_KEY"
    for value in (" ", 42):
        yield DRAFT + ".transitions.complete.display_name", value, "INVALID_DEFINITION"


def graph_cases():
    for field, value in (("initial_node", "draft"), ("input_schema", {}),
                         ("variables", {"key": {}}), ("events", {"event": {}}), ("nodes", {})):
        yield MACHINE + "." + field, value, field
    yield DRAFT + ".display_name", " ", "display_name"
    yield DRAFT + ".instruction", " ", "instruction"
    yield DRAFT + ".instruction", DELETE, "instruction"
    yield DRAFT + ".assignee", DELETE, "assignee"
    yield DRAFT + ".assignee.binding", "missing", "binding not found"
    yield DRAFT + ".transitions.complete.targets", ["unknown"], "target not found"
    yield DRAFT + ".transitions.complete.targets", [], "target"
    yield DRAFT + ".transitions.complete.targets", ["draft"], "acyclic"
    yield DRAFT + ".transitions", {}, "transition"
    yield DRAFT + ".final_output", True, "final"
    yield NODES + ".publish.final_output", False, "final"
    yield NODES + ".publish.transitions", {"complete": {"targets": ["draft"]}}, "final"
    yield DRAFT + ".kind", "human_input", "assignee"
    yield MACHINE + ".human_input_channel", {"channel_type": " "}, "channel_type"
    yield MACHINE + ".human_input_channel", {
        "channel_type": "im", "fixed_group": {"conversation_type": "group", "conversation_id": " "},
    }, "conversation_id"
    yield DRAFT + ".assignee", {"type": "runtime_actor", "actor": "initiator"}, "runtime_actor"
    yield DRAFT + ".action", {}, "action"
    yield DRAFT + ".output_contract", {}, "output_contract"
    yield DRAFT + ".transitions.complete.guard", "false", "guard"
    for key, value, reason in (
        ("type", "rule", "judge.type"), ("criteria", [], "criteria"),
        ("outcomes", [], "outcomes"), ("outcomes", [" "], "outcome must not be empty"),
        ("outcomes", ["complete", "complete"], "duplicate judge outcome"),
        ("outcomes", ["missing"], "no transition"),
    ):
        judge = {"type": "llm", "criteria": ["Ready"], "outcomes": ["complete"]}
        judge[key] = value
        yield DRAFT + ".judge", judge, reason


def loop_cases():
    for field in ("mode", "max_iterations", "entry_node", "result_node", "continue_outcomes",
                  "break_outcomes", "exhausted_outcome", "nodes"):
        yield LOOP + "." + field, DELETE, "INVALID_DEFINITION"
    for field, value in (("nodes", []), ("continue_outcomes", []), ("continue_outcomes", "again"),
                         ("break_outcomes", "done"), ("continue_display_name", " ")):
        yield LOOP + "." + field, value, "INVALID_DEFINITION"
    yield LOOP + ".nodes.review.judge.extra", True, "UNKNOWN_KEY"
    yield LOOP, [], "INVALID_DEFINITION"
    yield LOOP + ".iterations", 2, "UNKNOWN_KEY"
    yield LOOP + ".nodes.review.assignee.extra", True, "UNKNOWN_KEY"
    yield LOOP + ".nodes.input.transitions.complete.bad", True, "UNKNOWN_KEY"
    yield LOOP + ".nodes.bad id", {}, "FORMAT"


def check_definitions(request):
    count = 0

    def validate(doc):
        nonlocal count
        count += 1
        payload = doc if isinstance(doc, str) else json.dumps(doc)
        return request("POST", "/collaboration/definitions/validate", {"definition_yaml": payload})

    def reject(doc, code, path="$", reason=""):
        result = validate(doc)
        errors = result.get("errors", [])
        assert result["valid"] is False and len(errors) == 1, (path, reason, errors)
        error = errors[0]
        assert (error["code"], error["path"]) == (code, path), (code, path, error)
        assert error["message"] and reason in error["message"], (reason, error)

    result = validate(workflow())
    assert result["valid"] and result["summary"] == {
        "participants": 1, "nodes": 2, "initial_nodes": ["draft"], "final_output_node": "publish",
    }
    assert {node["node_id"] for node in result["graph"]["nodes"]} == {"draft", "publish"}
    # Exercise block YAML as well as the JSON subset used by the mutation cases.
    single = validate("""
name: Release
participants:
  worker: {display_name: Editor, required: true}
runtime:
  kind: state_machine
  state_machine:
    version: 1
    graph_mode: acyclic
    nodes:
      finish:
        kind: bot_task
        display_name: Finish
        assignee: {type: bot_binding, binding: worker}
        instruction: Publish the draft
        final_output: true
""")
    assert single["valid"] and single["summary"]["initial_nodes"] == ["finish"]
    assert single["summary"]["final_output_node"] == "finish"
    for raw, code in (("name: [", "YAML_PARSE"), ("name: a\nname: b", "DUPLICATE_KEY"),
                      ("[]", "TYPE"), ("", "TYPE"), ("x" * (256 * 1024 + 1), "SIZE_LIMIT")):
        reject(raw, code)
    for path, value, code in shape_cases():
        reject(change(workflow(), path, value), code, "$." + path)
    for path, value, reason in graph_cases():
        reject(change(workflow(), path, value), "INVALID_DEFINITION", reason=reason)
    for path, value, code in loop_cases():
        reject(change(loop_definition(True), path, value), code, "$." + path)
    for fields, reason in (
        ({"node_timeout_ms": 0}, "greater than zero"),
        ({"max_attempts": 2}, "max_attempts"),
        ({}, "node_timeout_ms is required"),
        ({"notification": {"mode": "fixed_group"}}, "assignee"),
        ({"final_output": True}, "final_output"),
    ):
        doc = workflow()
        human = {"kind": "human_input", "display_name": "Approve", "instruction": "Choose",
                 "transitions": {"complete": {"targets": ["publish"]}}}
        human.update(fields)
        if fields:
            human.setdefault("node_timeout_ms", 1000)
        reject(change(doc, DRAFT, human), "INVALID_DEFINITION", reason=reason)
    for field, value, error_field in (
        ("max_iterations", 0, "max_iterations"), ("entry_node", "missing", "entry_node"),
        ("result_node", "missing", "result_node"), ("continue_outcomes", ["approved"], "break_outcomes"),
    ):
        reject(change(loop_definition(True), LOOP + "." + field, value),
               "INVALID_DEFINITION", "$." + LOOP + "." + error_field)
    reject(change(loop_definition(True), LOOP + ".mode", "forever"), "INVALID_DEFINITION", reason="forever")
    reject(loop_definition(True), "UNAVAILABLE_FEATURE", "$." + NODES)
    print(f"Collaboration definitions: {count} HTTP checks passed", flush=True)
