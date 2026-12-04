from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-EMPLOYEE-001",
    layer="service-api",
    suite="backend-employee",
    state="draft",
    covers=[
        "GET /api/digital-employee/settings",
        "GET /openapi/v1/bots/metadata/digital-employees",
    ],
    summary="Disabled integration hides its site and rejects anonymous employee discovery",
)
def test_disabled_employee_discovery(backend_client, e2e_recorder):
    settings = backend_client.get(
        "/api/digital-employee/settings", headers={"x-user-id": "employee-test"}
    )
    e2e_recorder.expect("settings status", settings.status_code, 200)
    data = settings.json()["data"]
    e2e_recorder.expect(
        "disabled integration", (data["enabled"], data["site_url"]), (False, "")
    )
    denied = backend_client.get(
        "/openapi/v1/bots/metadata/digital-employees",
        params={"creatorNo": "employee-test"},
    )
    e2e_recorder.expect("anonymous caller denied", denied.status_code, 401)
    e2e_recorder.expect("no employee records", denied.json().get("data"), None)


@e2e_case(
    id="BACKEND-EMPLOYEE-002",
    suite="backend-employee",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/metadata/digital-employees",
        "GET /openapi/v1/bots/metadata/digital-employees/{agent_id}",
    ],
    summary="Resolve a bindable service bot from the creator list to the same draft configuration",
)
def test_bindable_draft(binary_api, baseline, sim_api, e2e_recorder):
    catalog = "/openapi/v1/bots/metadata/digital-employees"
    agent_id = baseline("SIM_TEST_EMPLOYEE_AGENT_ID")
    response = binary_api.get(catalog, params={"creatorNo": sim_api.staff_id})
    response.raise_for_status()
    listing = response.json()
    e2e_recorder.expect("catalog available", listing["success"], True)
    summary = next(r for r in listing["data"] if r["agentId"] == agent_id)
    response = binary_api.get(
        catalog + "/" + agent_id, params={"versionStatus": "draft"}
    )
    response.raise_for_status()
    result = response.json()
    e2e_recorder.expect("draft resolved", result["success"], True)
    detail = result["data"]
    e2e_recorder.expect(
        "creator, identity and version",
        (
            detail["creatorNo"],
            detail["agentId"],
            detail["agentName"],
            detail["queriedVersionStatus"],
        ),
        (sim_api.staff_id, agent_id, summary["agentName"], "draft"),
    )
