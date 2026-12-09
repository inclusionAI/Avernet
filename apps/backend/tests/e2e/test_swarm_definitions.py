from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-SWARM-001",
    suite="backend-swarm-definitions",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/agentswarm/agent/definitions/add",
        "POST /openapi/v1/agentswarm/agent/definitions/update",
        "POST /openapi/v1/agentswarm/agent/definitions/list",
        "POST /openapi/v1/agentswarm/agent/definitions/get",
        "POST /openapi/v1/agentswarm/agent/definitions/versions",
        "POST /openapi/v1/agentswarm/agent/definitions/delete",
    ],
    summary="Update a named agent under optimistic concurrency and reconcile its live row with version history",
)
def test_definition_history(backend_client, resource_registry, e2e_recorder):
    root = "/openapi/v1/agentswarm/agent/definitions"
    owner = "owner-" + e2e_recorder.case_run_id

    def command(action, payload, status=200):
        response = backend_client.post(
            root + "/" + action,
            params={"tenant": "avernet"},
            headers={"x-user-id": owner},
            json=payload,
        )
        assert response.status_code == status, (action, response.status_code)
        return response.json()

    spec = {
        "name": "Review-" + e2e_recorder.case_run_id,
        "kind": "llm",
        "instructions": "Check the draft",
        "role": "Reviewer",
    }
    first = command("add", spec, 201)
    key = {"definition_id": first["definition_id"]}

    def remove():
        command("delete", key)
        command("get", key, 404)

    resource_registry.register("agent definition", key["definition_id"], remove)
    change = {
        **spec,
        **key,
        "definition_row_id": first["definition_row_id"],
        "instructions": "Review the revised draft",
    }
    current = command("update", change)
    command("update", change, 409)
    e2e_recorder.expect(
        "winning revision", command("get", key)["instructions"], change["instructions"]
    )
    listed = command("list", {"name": spec["name"]})["items"]
    e2e_recorder.expect(
        "single live id", [r["definition_id"] for r in listed], [key["definition_id"]]
    )
    versions = command("versions", key)["versions"]
    e2e_recorder.expect(
        "two revisions",
        sorted((r["definition_row_id"], r["is_live"]) for r in versions),
        [(first["definition_row_id"], False), (current["definition_row_id"], True)],
    )


@e2e_case(
    id="BACKEND-SWARM-003",
    suite="backend-swarm-run-admission",
    layer="service-api",
    state="ready",
    covers=["POST /openapi/v1/agentswarm/runs", "GET /openapi/v1/agentswarm/runs"],
    summary="Refuse a Bot-agent run without its passport source before allocating a run",
)
def test_missing_identity_cannot_start(backend_client, resource_registry, e2e_recorder):
    root = "/openapi/v1/agentswarm/runs"
    key = "unresolved-" + e2e_recorder.case_run_id
    query = {"tenant": "avernet"}
    headers = {"x-user-id": key}

    def matches():
        response = backend_client.get(
            root, params={**query, "keyword": key}, headers=headers
        )
        response.raise_for_status()
        return response.json()["items"]

    body = {
        **query,
        "goal": key,
        "agents": [{"name": "reviewer", "role": "Reviewer", "kind": "bot"}],
        "idempotency_key": key,
    }
    e2e_recorder.expect("initial run inventory", matches(), [])
    result = backend_client.post(root, json=body, headers=headers)
    e2e_recorder.expect(
        "identity source required",
        (result.status_code, "identity_bot_id" in result.json()["error"]),
        (400, True),
    )
    e2e_recorder.expect("no run allocated", matches(), [])
