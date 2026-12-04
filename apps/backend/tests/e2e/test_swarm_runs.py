from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-SWARM-002",
    suite="backend-swarm-run-observation",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/agentswarm/health",
        "GET /openapi/v1/agentswarm/ready",
        "GET /openapi/v1/agentswarm/runs",
        "GET /openapi/v1/agentswarm/runs/{run_id}",
        "GET /openapi/v1/agentswarm/runs/{run_id}/detail",
        "GET /openapi/v1/agentswarm/runs/{run_id}/events",
        "GET /openapi/v1/agentswarm/runs/{run_id}/report",
        "POST /openapi/v1/agentswarm/runs/{run_id}/cancel",
    ],
    summary="Reconcile a terminal run across tenant-scoped inventory, detail, SSE and its HTML report",
)
def test_terminal_run(binary_api, baseline, sim_api, e2e_recorder):
    import json

    root = "/openapi/v1/agentswarm"
    rid = baseline("SIM_SWARM_TERMINAL_RUN_ID")
    tenant = baseline("SIM_SWARM_TENANT")
    params = {"tenant": tenant}
    path = root + "/runs/" + rid

    def read(url, **query):
        response = binary_api.get(url, params={**params, **query})
        response.raise_for_status()
        return response.json()

    health = read(root + "/health")
    e2e_recorder.expect(
        "healthy service and version",
        (health["status"], bool(health["version"]), read(root + "/ready")["ready"]),
        ("ok", True, True),
    )
    detail = read(path + "/detail")
    summary = read(path)
    e2e_recorder.expect(
        "terminal record",
        (summary["run_id"], summary["status"], bool(summary["ended_at"])),
        (rid, detail["status"], True),
    )
    e2e_recorder.expect("tenant owns detail", detail["tenant"], tenant)
    page = 1
    while True:
        rows = read(root + "/runs", page=page, page_size=100, status=summary["status"])
        ids = [r["run_id"] for r in rows["items"]]
        if rid in ids or page * 100 >= rows["total"]:
            break
        page += 1
    e2e_recorder.expect("indexed run", rid in ids, True)
    events = binary_api.get(path + "/events", params=params)
    events.raise_for_status()
    terminal = [
        json.loads(line[6:])
        for line in events.text.splitlines()
        if line.startswith("data: ") and json.loads(line[6:]).get("event") == "terminal"
    ]
    e2e_recorder.expect(
        "one terminal event",
        [(r["run_id"], r["data"]["status"]) for r in terminal],
        [(rid, summary["status"])],
    )
    report = binary_api.get(path + "/report", params=params)
    report.raise_for_status()
    e2e_recorder.expect(
        "run report",
        ("text/html" in report.headers["content-type"], rid in report.text),
        (True, True),
    )
    denied = binary_api.post(
        path + "/cancel", params={"tenant": "absent-" + sim_api.run_id}
    )
    e2e_recorder.expect("other tenant cannot cancel", denied.status_code, 404)
    e2e_recorder.expect("terminal result preserved", read(path), summary)
