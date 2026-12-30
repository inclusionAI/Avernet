"""Read-only ClawWeb contracts on the deployed Simulator stack."""

from urllib.parse import quote

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="CLAWWEB-RECOVERY-001",
    layer="simulator",
    suite="clawweb-recovery",
    covers=[
        "GET /api/teamclaw/clawinsight/monitoring/session-recoveries/tasks",
        "GET /api/teamclaw/clawinsight/monitoring/session-recoveries/{taskId}",
    ],
    state="ready",
    summary="Reject task browsing and direct detail reads without a verified gateway user",
)
def test_task_reads_require_gateway_user(clawweb_sim_client, e2e_recorder):
    root = "/api/teamclaw/clawinsight/monitoring/session-recoveries"
    for target in ("tasks", "SR-e2e-absent"):
        response = clawweb_sim_client.get(f"{root}/{target}")
        e2e_recorder.expect(f"{target} HTTP", response.status_code, 401)
        e2e_recorder.expect(
            f"{target} denial", response.json(), {"error": "Gateway User Principal is required"}
        )


@e2e_case(
    id="CLAWWEB-RECOVERY-002",
    layer="simulator",
    suite="clawweb-recovery",
    covers=["GET /api/insight/v1/monitoring/records"],
    state="ready",
    summary="Keep recovery effect distinct from task status and reject invalid pagination",
)
def test_recovery_record_filters(clawweb_sim_client, e2e_recorder):
    valid = {"spaceId": "1", "status": "completed", "effect": "recovered", "page": 2, "pageSize": 10}
    # Valid filters reach the identity check. Invalid filters fail before any record is read.
    for name, params, status, code in (
        ("valid pair", valid, 401, "MONITORING_UNAUTHENTICATED"),
        ("effect as status", dict(valid, status="recovered"), 400, "MONITORING_INVALID_EVENT"),
        ("status as effect", dict(valid, effect="completed"), 400, "MONITORING_INVALID_EVENT"),
        ("zero page", dict(valid, page=0), 400, "MONITORING_INVALID_EVENT"),
    ):
        response = clawweb_sim_client.get("/api/insight/v1/monitoring/records", params=params)
        e2e_recorder.expect(f"{name} HTTP", response.status_code, status)
        e2e_recorder.expect(f"{name} code", response.json()["error"]["code"], code)
        e2e_recorder.expect(f"{name} cache policy", response.headers.get("cache-control"), "no-store")


@e2e_case(
    id="CLAWWEB-RECOVERY-003",
    layer="simulator",
    suite="clawweb-recovery",
    covers=[
        "GET /openapi/v1/clawinsight/monitoring/session-recoveries/tasks",
        "GET /openapi/v1/clawinsight/monitoring/session-recoveries/{taskId}",
    ],
    state="draft",
    summary="Page and filter the signed-in owner's completed tasks and reconcile the task detail",
)
def test_completed_task_readback(sim_api, e2e_recorder):
    # Only the gateway can supply a verified user to the TeamClaw routes.
    root = "/openapi/v1/clawinsight/monitoring/session-recoveries"

    def read(path, **params):
        status, payload = sim_api.request("GET", root + path, query=params, timeout=15)
        if status == 502 and isinstance(payload, dict) and payload.get("message") == "upstream unavailable":
            e2e_recorder.mark_blocked("Simulator gateway cannot reach ClawWeb")
        e2e_recorder.expect(f"{path} HTTP", status, 200)
        return payload

    tasks = read("/tasks", status="completed", pageSize="2")
    e2e_recorder.expect("first page", [tasks["page"], tasks["pageSize"]], [1, 2])
    if tasks["total"] < 2:
        e2e_recorder.mark_blocked("Two completed tasks owned by the Simulator user are required")
    e2e_recorder.expect("at least two completed tasks", tasks["total"] >= 2, True)
    e2e_recorder.expect("two completed fixtures", len(tasks["items"]), 2)
    first, second = tasks["items"]
    e2e_recorder.expect("distinct rows", first["taskId"] != second["taskId"], True)
    for row in (first, second):
        e2e_recorder.expect("completed owner row", [row["entityId"], row["status"]], [sim_api.staff_id, "completed"])
    page = read("/tasks", status="completed", page="2", pageSize="1")
    e2e_recorder.expect("second page", [page["page"], page["total"]], [2, tasks["total"]])
    e2e_recorder.expect("second task", [row["taskId"] for row in page["items"]], [second["taskId"]])

    filters = {"status": "completed", "botId": first["botId"], "env": first["env"]}
    scoped = read("/tasks", **filters)
    e2e_recorder.expect("newest matching task", [r["taskId"] for r in scoped["items"][:1]], [first["taskId"]])
    for row in scoped["items"]:
        e2e_recorder.expect(
            "owner and filters",
            [row["entityId"], row["botId"], row["env"], row["status"]],
            [sim_api.staff_id, first["botId"], first["env"], "completed"],
        )
    # The first task matched all three filters. Changing any one must exclude it,
    # even if every completed fixture happens to share the same Bot and environment.
    different = {
        "botId": "other-bot" if first["botId"] != "other-bot" else "another-bot",
        "env": "dev" if first["env"] != "dev" else "prod",
        "status": "failed",
    }
    for key, value in different.items():
        other = read("/tasks", **{**filters, key: value})
        e2e_recorder.expect(
            f"exclude task by {key}", first["taskId"] in [row["taskId"] for row in other["items"]], False
        )

    detail = read("/" + quote(first["taskId"], safe=""))
    e2e_recorder.expect("same task", detail["taskId"], first["taskId"])
    e2e_recorder.expect("same session", detail["request"]["session_key"] == first["sessionKey"], True)
    e2e_recorder.expect("completed task", detail["status"], "completed")
    e2e_recorder.expect("recorded effect", detail["judgment"]["effect"], first["effect"])
