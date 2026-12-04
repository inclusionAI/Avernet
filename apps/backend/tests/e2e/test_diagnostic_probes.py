from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-PROBE-001",
    suite="backend-probe-admission",
    layer="service-api",
    state="draft",
    covers=["GET /openapi/v1/bots/loadtest/hello"],
    summary="Compare the signed user response with missing and invalid principal admission at the load probe",
)
def test_load_probe_admission(backend_client, signed_api, e2e_recorder):
    call, _ = signed_api
    path = "/openapi/v1/bots/loadtest/hello"
    for headers in ({}, {"X-Avernet-Principal": "invalid-signature"}):
        denied = backend_client.get(path, headers=headers)
        e2e_recorder.expect(
            "no public probe payload",
            (denied.status_code, denied.json().get("data")),
            (401, None),
        )
    e2e_recorder.expect(
        "authenticated probe", call("GET", path), {"message": "hello world"}
    )
