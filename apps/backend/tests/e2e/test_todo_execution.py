from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-TODO-001",
    suite="backend-todo-execution-history",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/stages",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/progress",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/events",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/artifacts/{artifact_id}/content",
    ],
    summary="Resolve a completed Todo across its space, stages, progress, events and downloadable artifact",
)
def test_completed_todo(api, binary_api, baseline, sim_api, listed_item, e2e_recorder):
    import hashlib

    root = "/openapi/v1/collaboration/tasks/todos"
    tid = baseline("SIM_COMPLETED_TODO_ID")
    aid = baseline("SIM_TODO_ARTIFACT_ID")
    digest = baseline("SIM_TODO_ARTIFACT_SHA256")
    path = root + "/" + tid
    todo = api("GET", path)
    e2e_recorder.expect(
        "completed Todo", (todo["todo_id"], bool(todo["completed_at"])), (tid, True)
    )
    listed = listed_item(
        root, "todo_id", tid, space_id=todo["space_id"], keyword=todo["title"]
    )
    e2e_recorder.expect("space status", listed["status"], todo["status"])
    stages = api("GET", path + "/stages")
    e2e_recorder.expect(
        "stages for the same version",
        bool(stages)
        and all(
            r["todo_id"] == tid
            and r["template_version_id"] == todo["template_version_id"]
            for r in stages
        ),
        True,
    )
    progress = api("GET", path + "/progress")
    e2e_recorder.expect(
        "execution projection",
        (progress["todo_id"], progress["status"]),
        (tid, todo["status"]),
    )
    events = api("GET", path + "/events")
    seq = [r["event_seq"] for r in events]
    e2e_recorder.expect(
        "ordered unique events", bool(seq) and seq == sorted(set(seq)), True
    )
    artifacts = path + "/artifacts"
    record = next(r for r in api("GET", artifacts) if r["artifact_id"] == aid)
    e2e_recorder.expect("owned output", record["todo_id"], tid)
    response = binary_api.get(
        artifacts + "/" + aid + "/content", params={"disposition": "attachment"}
    )
    response.raise_for_status()
    e2e_recorder.expect(
        "artifact bytes and disposition",
        (
            hashlib.sha256(response.content).hexdigest(),
            response.headers["content-disposition"].startswith("attachment"),
        ),
        (digest, True),
    )


@e2e_case(
    id="BACKEND-TODO-002",
    suite="backend-todo-command-admission",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/run",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/resume",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/cancel",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/acceptance",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/stages/{stage_instance_id}/complete",
    ],
    summary="Reject commands addressed to an absent Todo and verify its space never acquires a task",
)
def test_missing_todo_commands(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    spaces = "/openapi/v1/bots/spaces"
    space = call(
        "POST", spaces + "/create", 201, body={"space_name": owner, "skipSC": True}
    )
    sid = space["space_id"]

    def remove():
        path = f"{spaces}/{sid}"
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("todo space", str(sid), remove)
    root = "/openapi/v1/collaboration/tasks/todos"
    path = root + "/absent-" + e2e_recorder.case_run_id
    before = call("GET", root, query={"space_id": sid})
    e2e_recorder.expect("new space worklist", before, {"total": 0, "items": []})
    for command, body in (
        ("run", None),
        ("resume", None),
        ("cancel", {"reason": "No task"}),
        ("acceptance", {"decision_id": owner, "verdict": "approved"}),
        ("stages/missing/complete", {"summary": "No stage", "idempotency_key": owner}),
    ):
        call("POST", path + "/" + command, 404, body=body)
    call("GET", path, 404)
    e2e_recorder.expect(
        "worklist preserved", call("GET", root, query={"space_id": sid}), before
    )


@e2e_case(
    id="BACKEND-TODO-003",
    suite="backend-todo-product-interactions",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/interactions",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-interactions/{interaction_id}/cancel",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/product-state/sync",
    ],
    summary="Keep interaction history and blocking state unchanged when a completed product Todo receives a late message",
)
def test_terminal_interaction_guard(api, baseline, sim_api, e2e_recorder):
    path = "/openapi/v1/collaboration/tasks/todos/" + baseline("SIM_COMPLETED_TODO_ID")
    todo = api("GET", path)
    e2e_recorder.expect("completed baseline", bool(todo["completed_at"]), True)
    product = path + "/product-interactions"
    before = api("GET", product)
    legacy = path + "/interactions"
    messages = api("GET", legacy)
    api("POST", legacy, 409, body={"message": "Late review"})
    api(
        "POST",
        product,
        409,
        body={"client_request_id": sim_api.run_id, "message": "Late revision"},
    )
    missing = path.rsplit("/", 1)[0] + "/absent-" + sim_api.run_id
    api("POST", missing + "/product-interactions/missing/cancel", 404)
    api("POST", missing + "/product-state/sync", 404)
    after = api("GET", product)
    e2e_recorder.expect(
        "no additional interaction",
        [r["interaction_id"] for r in after["items"]],
        [r["interaction_id"] for r in before["items"]],
    )
    e2e_recorder.expect(
        "blocking interaction preserved",
        (after["can_send"], after["blocking_interaction_id"]),
        (before["can_send"], before["blocking_interaction_id"]),
    )
    e2e_recorder.expect(
        "legacy history preserved",
        [r["event_id"] for r in api("GET", legacy)],
        [r["event_id"] for r in messages],
    )
