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
