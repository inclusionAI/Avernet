from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-HARNESS-001",
    suite="backend-harness",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/harness/dim-history",
        "GET /openapi/v1/bots/{bot_id}/harness/dim-report",
        "POST /openapi/v1/bots/{bot_id}/harness/preview",
        "POST /openapi/v1/bots/{bot_id}/harness/apply",
        "POST /openapi/v1/bots/{bot_id}/harness/rollback",
    ],
    summary="Reject an unknown patch at preview, apply and rollback without changing the bot's diagnostic history",
)
def test_missing_patch_preserves_reports(bot_path, api, sim_api, e2e_recorder):
    path = bot_path + "/harness"
    query = {"entity_id": sim_api.staff_id}
    subject = {**query, "entity_type": "staff"}
    before = api("GET", path + "/dim-history", **query)
    report = api("GET", path + "/dim-report", **query)
    e2e_recorder.expect(
        "report scope",
        (report["bot_id"], report["entity_id"]),
        (bot_path.rsplit("/", 1)[1], sim_api.staff_id),
    )
    for operation, payload in (
        ("preview", {"patch_id_list": [-1]}),
        ("apply", {"patch_id_list": [-1]}),
        ("rollback", {"patch_id": -1}),
    ):
        api("POST", path + "/" + operation, 404, body={**subject, **payload})
    after = api("GET", path + "/dim-history", **query)
    e2e_recorder.expect("unmodified history", after["items"], before["items"])


@e2e_case(
    id="BACKEND-HARNESS-002",
    suite="backend-harness",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/harness/diagnose",
        "GET /openapi/v1/bots/{bot_id}/harness/dim-history",
    ],
    summary="Trace an asynchronous diagnostic scan into the bot owner's completed history",
)
def test_scan_history(bot_path, api, sim_api, e2e_recorder):
    path = bot_path + "/harness"
    scan = api(
        "POST",
        path + "/diagnose",
        body={"entity_type": "staff", "entity_id": sim_api.staff_id},
    )
    e2e_recorder.expect("started", scan["status"], "scanning")

    def finished():
        history = api("GET", path + "/dim-history", entity_id=sim_api.staff_id)
        row = next((r for r in history["items"] if r["id"] == scan["scan_id"]), {})
        return row.get("status") in ("completed", "failed"), row

    row = sim_api.wait_until(finished, desc="harness scan completion")
    e2e_recorder.expect(
        "completed owner scan",
        (row["status"], row["entity_id"], row["bot_id"], row["trigger_source"]),
        ("completed", sim_api.staff_id, bot_path.rsplit("/", 1)[1], "openapi"),
    )
