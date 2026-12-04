from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-IMPORT-001",
    suite="backend-todo-source-discovery",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/projects",
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/projects/{project_id}/work-items",
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/projects/{project_id}/work-items/{work_item_id}",
        "POST /openapi/v1/collaboration/tasks/todos/products/dima-imports",
        "POST /openapi/v1/collaboration/tasks/todos",
    ],
    summary="Match a selectable source item to its import preview and fail invalid create requests before producing a Todo",
)
def test_source_preview(api, baseline, sim_api, e2e_recorder):
    root = "/openapi/v1/collaboration/tasks/todos"
    pid = baseline("SIM_TODO_SOURCE_PROJECT")
    item_id = baseline("SIM_TODO_SOURCE_ITEM")
    space_id = int(baseline("SIM_TODO_SPACE_ID"))
    projects = root + "/sources/dima/projects"
    e2e_recorder.expect(
        "visible project", pid in [r["id"] for r in api("GET", projects)], True
    )
    items = projects + "/" + pid + "/work-items"
    draft = api("GET", items + "/" + item_id)
    listed = api("GET", items, query=draft["title"])
    candidate = next(r for r in listed if r["id"] == item_id)
    e2e_recorder.expect(
        "preview identity",
        (draft["project_id"], draft["category"], draft["title"]),
        (candidate["project_id"], candidate["category"], candidate["title"]),
    )
    title = "invalid-" + sim_api.run_id
    api("POST", root, 422, body={"space_id": space_id, "title": title})
    api(
        "POST",
        root + "/products/dima-imports",
        422,
        body={"space_id": space_id, "items": []},
    )
    e2e_recorder.expect(
        "no partial Todo",
        api("GET", root, space_id=space_id, keyword=title)["items"],
        [],
    )


@e2e_case(
    id="BACKEND-IMPORT-002",
    suite="backend-todo-auto-import-rules",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules",
        "POST /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules",
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/active",
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}",
        "PATCH /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}",
        "GET /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/progress",
        "POST /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/checkpoints",
        "POST /openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules/{rule_id}/todos",
    ],
    summary="Verify a disabled rule stays out of scheduling and rejects imports and checkpoints outside its configured source",
)
def test_disabled_rule(api, sim_api, baseline, e2e_recorder):
    root = "/openapi/v1/collaboration/tasks/todos/sources/dima/auto-import-rules"
    rid = baseline("SIM_DISABLED_IMPORT_RULE_ID")
    path = root + "/" + rid
    rule = api("GET", path)
    e2e_recorder.expect("disabled rule", rule["status"], "disabled")
    sid = rule["space_id"]
    # The account is a member of the rule's space.
    listed = api("GET", root, space_id=sid)
    e2e_recorder.expect(
        "visible but unscheduled",
        (
            rid in [r["rule_id"] for r in listed],
            rid in [r["rule_id"] for r in api("GET", root + "/active", space_id=sid)],
        ),
        (True, False),
    )
    source = {
        "container_id": "absent-" + sim_api.run_id,
        "item_id": sim_api.run_id,
        "type": "dima",
    }
    api(
        "POST",
        path + "/todos",
        409,
        body={"title": "Disabled rule", "description": "No import", "source": source},
    )
    params = {
        "source_container_id": source["container_id"],
        "source_item_id": source["item_id"],
    }
    api(
        "POST",
        path + "/checkpoints",
        400,
        body={
            **params,
            "source_updated_at": "2026-01-01T00:00:00Z",
            "status": "skipped",
        },
    )
    api("PATCH", path, 422, body={"status": "active"})
    api(
        "POST",
        root,
        422,
        body={"space_id": sid, "name": sim_api.run_id, "source_container_ids": []},
    )
    e2e_recorder.expect("no checkpoint", api("GET", path + "/progress", **params), [])
    after = api("GET", path)
    e2e_recorder.expect(
        "no cursor advance",
        (after["status"], after["cursor_updated_at"]),
        ("disabled", rule["cursor_updated_at"]),
    )
