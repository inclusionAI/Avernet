from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-TEMPLATE-001",
    suite="backend-todo-template-versions",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/todo-template-capabilities",
        "POST /openapi/v1/collaboration/tasks/todos/from-template",
        "POST /openapi/v1/collaboration/tasks/todo-templates",
        "GET /openapi/v1/collaboration/tasks/todo-templates",
        "GET /openapi/v1/collaboration/tasks/todo-templates/{template_id}",
        "GET /openapi/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}",
        "PUT /openapi/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}",
        "POST /openapi/v1/collaboration/tasks/todo-templates/{template_id}/versions",
        "POST /openapi/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}/validate",
        "POST /openapi/v1/collaboration/tasks/todo-templates/{template_id}/versions/{version_id}/publish",
        "POST /openapi/v1/collaboration/tasks/todo-templates/{template_id}/activate",
        "POST /openapi/v1/collaboration/tasks/todo-templates/{template_id}/archive",
    ],
    summary="Resolve a published template version against supported capabilities and preserve it across nonmember lifecycle requests",
)
def test_template_version_boundary(
    api, sim_api, simulator_space, resource_registry, listed_item, e2e_recorder
):
    root = "/openapi/v1/collaboration/tasks"
    collection = root + "/todo-templates"
    space_id, _ = simulator_space
    created = api(
        "POST",
        collection,
        201,
        body={
            "space_id": space_id,
            "definition": {
                "schema_version": "1.0",
                "name": "Review " + sim_api.run_id,
                "description": "Review a disposable Todo",
                "binding_schema": [],
                "stages": [
                    {
                        "key": "review",
                        "name": "Review",
                        "purpose": "Review the Todo result",
                        "stage_kind": "human",
                        "executor_ref": {
                            "source": "fixed",
                            "subject_type": "human",
                            "subject_id": sim_api.staff_id,
                        },
                    }
                ],
            },
        },
    )
    tid = created["template"]["template_id"]
    path = collection + "/" + tid

    def archive_template():
        api("POST", path + "/archive")
        assert api("GET", path)["template"]["status"] == "archived"
        active = api("GET", collection, space_id=space_id, status="active")
        assert active["total"] == 0

    resource_registry.register("Todo template", tid, archive_template)
    draft_id = created["versions"][0]["template_version_id"]
    api("POST", f"{path}/versions/{draft_id}/publish")
    outsider = sim_api.clone_as(staff_id="003" if sim_api.staff_id == "002" else "002")
    before = api("GET", path)
    template = before["template"]
    versions = path + "/versions"
    version = versions + "/" + template["published_version_id"]
    detail = api("GET", version)
    caps = api("GET", root + "/todo-template-capabilities")
    e2e_recorder.expect(
        "supported published schema",
        detail["schema_version"] in caps["supported_schema_versions"],
        True,
    )
    listed = listed_item(collection, "template_id", tid, space_id=template["space_id"])
    e2e_recorder.expect(
        "listed published version",
        listed["published_version_id"],
        detail["template_version_id"],
    )
    denied, _ = outsider.request("GET", path, query={"user_id": outsider.staff_id})
    e2e_recorder.expect("nonmember cannot read template", denied, 403)
    title = "Denied template use " + sim_api.run_id
    status, _ = outsider.request(
        "POST",
        root + "/todos/from-template",
        query={"space_id": template["space_id"], "user_id": outsider.staff_id},
        body={
            "template_id": tid,
            "template_version_id": detail["template_version_id"],
            "title": title,
            "description": "Nonmember request",
            "participant_bindings": {},
        },
    )
    e2e_recorder.expect("nonmember cannot instantiate", status, 403)
    todos = api("GET", root + "/todos", space_id=template["space_id"], keyword=title)
    e2e_recorder.expect("no task created", todos["items"], [])
    definition = {"definition": detail["definition"]}
    for method, url, body in (
        ("POST", collection, {**definition, "space_id": template["space_id"]}),
        ("POST", versions, None),
        ("PUT", version, definition),
        ("POST", version + "/validate", None),
        ("POST", version + "/publish", None),
        ("POST", path + "/archive", None),
        ("POST", path + "/activate", None),
    ):
        status, _ = outsider.request(
            method, url, query={"user_id": outsider.staff_id}, body=body
        )
        e2e_recorder.expect("nonmember refused " + method + url, status, 403)
    e2e_recorder.expect(
        "published version history preserved", api("GET", path) == before, True
    )
