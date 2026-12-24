"""ClawWeb Simulator black-box smoke E2E cases."""

from __future__ import annotations

from uuid import uuid4

from avernet_e2e.marker import e2e_case


def _minimal_workflow_spec(workflow_id: str) -> dict[str, object]:
    return {
        "id": workflow_id,
        "version": "1",
        "title": f"Simulator smoke {workflow_id}",
        "nodes": [
            {
                "id": "step_1",
                "title": "Smoke step",
                "executor": {"type": "shell", "command": "echo ok"},
            }
        ],
    }


@e2e_case(
    id="CLAWWEB-HEALTH-001",
    layer="simulator",
    suite="clawweb-simulator",
    covers=["GET /health"],
    state="ready",
    summary="Verify ClawWeb live health, database backend readiness, and SPA root response",
)
def test_clawweb_health_and_spa(clawweb_sim_client, e2e_recorder) -> None:
    health_resp = clawweb_sim_client.get("/health")
    e2e_recorder.expect("health_status", health_resp.status_code, 200)
    health_body = health_resp.json()
    db_type = health_body.get("db")
    e2e_recorder.expect(
        "health_payload",
        (
            health_body.get("status"),
            isinstance(db_type, str) and db_type not in ("", "noop"),
            health_body.get("clawevolveImplementation"),
        ),
        ("ok", True, "avernet"),
    )

    root_resp = clawweb_sim_client.get("/")
    e2e_recorder.expect("root_status", root_resp.status_code, 200)
    content_type = root_resp.headers.get("content-type", "").lower()
    html = root_resp.text.lower()
    e2e_recorder.expect(
        "root_html_spa",
        ("text/html" in content_type, "<html" in html or "<!doctype html" in html),
        (True, True),
    )


@e2e_case(
    id="CLAWWEB-VALIDATE-001",
    layer="simulator",
    suite="clawweb-simulator",
    covers=["POST /api/workflows/validate"],
    state="ready",
    summary="Verify ClawWeb workflow spec validation for valid DAG, invalid spec, and malformed body",
)
def test_clawweb_validate_contract(
    clawweb_sim_client,
    resource_registry,
    e2e_recorder,
) -> None:
    del resource_registry
    valid_spec = _minimal_workflow_spec("sim-validate-ok")
    valid_resp = clawweb_sim_client.post(
        "/api/workflows/validate",
        json={"spec": valid_spec},
    )
    e2e_recorder.expect("valid_spec_status", valid_resp.status_code, 200)
    valid_body = valid_resp.json()
    e2e_recorder.expect(
        "valid_spec_result",
        (
            valid_body.get("valid"),
            valid_body.get("issues"),
            (valid_body.get("normalizedSpec") or {}).get("id"),
        ),
        (True, [], "sim-validate-ok"),
    )

    invalid_resp = clawweb_sim_client.post(
        "/api/workflows/validate",
        json={
            "spec": {
                "id": "sim-validate-bad",
                "version": "1",
                "title": "Empty nodes DAG",
                "nodes": [],
            }
        },
    )
    e2e_recorder.expect("invalid_spec_status", invalid_resp.status_code, 200)
    invalid_body = invalid_resp.json()
    issues = invalid_body.get("issues")
    e2e_recorder.expect(
        "invalid_spec_result",
        (
            invalid_body.get("valid"),
            isinstance(issues, list) and len(issues) > 0,
            invalid_body.get("normalizedSpec") is None,
        ),
        (False, True, True),
    )

    bad_body_resp = clawweb_sim_client.post("/api/workflows/validate", json={})
    e2e_recorder.expect("malformed_body_status", bad_body_resp.status_code, 400)
    e2e_recorder.expect(
        "malformed_body_error",
        isinstance(bad_body_resp.json().get("error"), str),
        True,
    )


@e2e_case(
    id="CLAWWEB-AUTH-001",
    layer="simulator",
    suite="clawweb-simulator",
    state="ready",
    covers=[
        "GET /api/workflows/{workflowId}",
        "GET /api/workflows/space-accessible",
        "GET /api/workflows/{workflowId}/history/{version}",
        "DELETE /api/workflows/{workflowId}",
    ],
    summary="Workflow read and delete routes fail closed without authentication",
)
def test_workflow_routes_fail_closed_without_auth(
    clawweb_sim_client,
    e2e_recorder,
) -> None:
    probe_id = f"sim-unauth-probe-{uuid4().hex[:8]}"

    get_resp = clawweb_sim_client.get(f"/api/workflows/{probe_id}")
    e2e_recorder.expect(
        "get_workflow_unauth_status",
        get_resp.status_code,
        401,
        note=f"GET /api/workflows/{probe_id}",
    )
    get_body = get_resp.json()
    e2e_recorder.expect(
        "get_workflow_unauth_payload",
        isinstance(get_body, dict)
        and bool(get_body.get("error") or get_body.get("code")),
        True,
    )

    space_resp = clawweb_sim_client.get("/api/workflows/space-accessible")
    e2e_recorder.expect(
        "space_accessible_unauth_status",
        space_resp.status_code,
        401,
        note="GET /api/workflows/space-accessible",
    )
    e2e_recorder.expect(
        "space_accessible_unauth_payload",
        isinstance(space_resp.json(), dict),
        True,
    )

    history_resp = clawweb_sim_client.get(f"/api/workflows/{probe_id}/history/1")
    e2e_recorder.expect(
        "history_unauth_status",
        history_resp.status_code,
        401,
        note=f"GET /api/workflows/{probe_id}/history/1",
    )
    e2e_recorder.expect(
        "history_unauth_payload",
        isinstance(history_resp.json(), dict),
        True,
    )

    delete_resp = clawweb_sim_client.delete(f"/api/workflows/{probe_id}")
    e2e_recorder.expect(
        "delete_workflow_unauth_status",
        delete_resp.status_code in (401, 403),
        True,
        note=f"DELETE /api/workflows/{probe_id} returned {delete_resp.status_code}",
    )
    delete_body = delete_resp.json()
    e2e_recorder.expect(
        "delete_workflow_unauth_payload",
        isinstance(delete_body, dict)
        and bool(delete_body.get("error") or delete_body.get("code")),
        True,
    )
