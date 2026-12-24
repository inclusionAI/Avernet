"""ClawWeb Simulator black-box smoke E2E cases."""

from __future__ import annotations

from uuid import uuid4

import httpx

from avernet_e2e.marker import e2e_case


def _delete_workflow_idempotent(
    base_url: str,
    headers: dict[str, str],
    workflow_id: str,
) -> None:
    """Idempotently delete a disposable workflow during cleanup."""
    with httpx.Client(
        base_url=base_url,
        headers=headers,
        trust_env=False,
        timeout=15.0,
    ) as client:
        resp = client.delete(f"/api/workflows/{workflow_id}")
        # After deletion, workflow permissions are cascade-removed so a repeat
        # DELETE returns 403 for non-admin actors or 404 for admin actors.
        assert resp.status_code in (200, 403, 404), (
            f"Cleanup DELETE /api/workflows/{workflow_id} failed: "
            f"{resp.status_code} {resp.text}"
        )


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
    id="CLAWWEB-WORKFLOW-001",
    layer="simulator",
    suite="clawweb-simulator",
    covers=[
        "POST /api/workflows/save",
        "GET /api/workflows/{workflowId}",
        "GET /api/workflows/{workflowId}/history/{version}",
        "DELETE /api/workflows/{workflowId}",
    ],
    state="ready",
    summary="Verify ClawWeb workflow save, readback, version history, and delete persistence lifecycle",
)
def test_clawweb_workflow_lifecycle(
    clawweb_sim_client,
    resource_registry,
    e2e_recorder,
) -> None:
    suffix = uuid4().hex[:8]
    workflow_id = f"sim-wf-{suffix}"
    actor_id = f"sim-user-{suffix}"
    headers = {"X-User-Id": actor_id}
    base_url = str(clawweb_sim_client.base_url)

    resource_registry.register(
        "clawweb_workflow",
        workflow_id,
        lambda: _delete_workflow_idempotent(base_url, headers, workflow_id),
    )

    save_resp = clawweb_sim_client.post(
        "/api/workflows/save",
        headers=headers,
        json={
            "workflowId": workflow_id,
            "botOwnerId": actor_id,
            "spec": _minimal_workflow_spec(workflow_id),
        },
    )
    e2e_recorder.expect("save_status", save_resp.status_code, 200)
    save_body = save_resp.json()
    e2e_recorder.expect(
        "save_payload",
        (save_body.get("id"), len(save_body.get("nodes") or [])),
        (workflow_id, 1),
    )

    get_resp = clawweb_sim_client.get(
        f"/api/workflows/{workflow_id}",
        headers=headers,
    )
    e2e_recorder.expect("get_status", get_resp.status_code, 200)
    get_body = get_resp.json()
    e2e_recorder.expect(
        "get_payload",
        (
            get_body.get("id"),
            get_body.get("version"),
            (get_body.get("nodes") or [{}])[0].get("id"),
        ),
        (workflow_id, 1, "step_1"),
    )

    hist_resp = clawweb_sim_client.get(
        f"/api/workflows/{workflow_id}/history/1",
        headers=headers,
    )
    e2e_recorder.expect("history_status", hist_resp.status_code, 200)
    hist_body = hist_resp.json()
    e2e_recorder.expect(
        "history_payload",
        (
            hist_body.get("workflowId"),
            hist_body.get("version"),
            hist_body.get("action"),
            isinstance(hist_body.get("specJson"), str)
            and workflow_id in hist_body["specJson"],
        ),
        (workflow_id, 1, "edit", True),
    )

    del_resp = clawweb_sim_client.delete(
        f"/api/workflows/{workflow_id}",
        headers=headers,
    )
    e2e_recorder.expect("delete_status", del_resp.status_code, 200)
    e2e_recorder.expect("delete_ok", del_resp.json().get("ok"), True)

    after_del = clawweb_sim_client.get(
        f"/api/workflows/{workflow_id}",
        headers=headers,
    )
    e2e_recorder.expect(
        "deleted_inaccessible",
        after_del.status_code in (403, 404),
        True,
    )
