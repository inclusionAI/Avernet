from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-TODO-001",
    suite="backend-todo-execution-history",
    layer="service-api",
    state="ready",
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
def test_completed_todo(signed_api, completed_todo, resource_registry, e2e_recorder):
    import hashlib

    root = "/openapi/v1/collaboration/tasks/todos"
    call, _owner = signed_api
    tid, aid, digest = completed_todo(resource_registry)
    path = root + "/" + tid
    todo = call("GET", path)
    e2e_recorder.expect(
        "completed Todo",
        (todo["todo_id"], todo["status"], bool(todo["completed_at"])),
        (tid, "completed", True),
    )
    page = call(
        "GET", root, query={"space_id": todo["space_id"], "keyword": todo["title"]}
    )
    (listed,) = [row for row in page["items"] if row["todo_id"] == tid]
    e2e_recorder.expect("space status", listed["status"], todo["status"])
    stages = call("GET", path + "/stages")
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
    progress = call("GET", path + "/progress")
    e2e_recorder.expect(
        "execution projection",
        (progress["todo_id"], progress["status"]),
        (tid, todo["status"]),
    )
    events = call("GET", path + "/events")
    seq = [r["event_seq"] for r in events]
    e2e_recorder.expect(
        "ordered unique events", bool(seq) and seq == sorted(set(seq)), True
    )
    artifacts = path + "/artifacts"
    record = next(r for r in call("GET", artifacts) if r["artifact_id"] == aid)
    e2e_recorder.expect("owned output", record["todo_id"], tid)
    response = call(
        "GET",
        artifacts + "/" + aid + "/content",
        query={"disposition": "attachment"},
        raw=True,
    )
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
    layer="service-api",
    state="ready",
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
def test_terminal_interaction_guard(
    signed_api, completed_todo, resource_registry, e2e_recorder
):
    call, _owner = signed_api
    tid, _artifact_id, _digest = completed_todo(resource_registry, product=True)
    path = "/openapi/v1/collaboration/tasks/todos/" + tid
    todo = call("GET", path)
    e2e_recorder.expect(
        "completed baseline",
        (todo["status"], bool(todo["completed_at"])),
        ("completed", True),
    )
    product = path + "/product-interactions"
    before = call("GET", product)
    e2e_recorder.expect(
        "Product Runtime history available", before["timeline"].get("error_code"), None
    )
    legacy = path + "/interactions"
    messages = call("GET", legacy)
    legacy_conflict = call(
        "POST", legacy, 409, body={"message": "Late review"}, raw=True
    )
    e2e_recorder.expect(
        "legacy terminal conflict",
        legacy_conflict.json()["message"],
        "Todo state conflict",
    )
    product_conflict = call(
        "POST",
        product,
        409,
        body={
            "client_request_id": e2e_recorder.case_run_id,
            "message": "Late revision",
        },
        raw=True,
    )
    e2e_recorder.expect(
        "product terminal conflict",
        product_conflict.json()["message"],
        "Todo is terminal",
    )
    missing = path.rsplit("/", 1)[0] + "/absent-" + e2e_recorder.case_run_id
    call("POST", missing + "/product-interactions/missing/cancel", 404)
    call("POST", missing + "/product-state/sync", 404)
    after = call("GET", product)
    e2e_recorder.expect(
        "Product Runtime history still available",
        after["timeline"].get("error_code"),
        None,
    )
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
        [r["event_id"] for r in call("GET", legacy)],
        [r["event_id"] for r in messages],
    )
