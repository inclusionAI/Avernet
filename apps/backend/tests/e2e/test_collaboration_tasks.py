from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-COLLAB-001",
    suite="backend-task-discovery",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/list",
        "GET /openapi/v1/collaboration/tasks/by_session",
        "GET /openapi/v1/collaboration/tasks/trajectory",
        "GET /openapi/v1/collaboration/tasks/dashboard",
    ],
    summary="Resolve a completed collaboration by its session, dashboard, trajectory and persisted task identifier",
)
def test_task_projections(signed_api, completed_collaboration, e2e_recorder):
    call, _owner = signed_api
    root = "/openapi/v1/collaboration/tasks"
    tid, sid = completed_collaboration
    listed = call("GET", root + "/list", query={"task_ids": tid})
    e2e_recorder.expect("exact persisted task", [r["task_id"] for r in listed], [tid])
    related = call("GET", root + "/by_session", query={"session_id": sid})
    e2e_recorder.expect(
        "session task", tid in [r["task_id"] for r in related["items"]], True
    )
    trajectory = call(
        "GET", root + "/trajectory", query={"task_id": tid, "do_analysis": False}
    )
    e2e_recorder.expect(
        "recorded trajectory",
        (trajectory["task_id"], bool(trajectory["timeline"])),
        (tid, True),
    )
    graph = call("GET", root + "/dashboard", query={"task_id": tid})
    e2e_recorder.expect(
        "same execution", tid in [node["task_id"] for node in graph["tasks"]], True
    )


@e2e_case(
    id="BACKEND-COLLAB-002",
    suite="backend-task-intake",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/execute",
        "GET /openapi/v1/collaboration/tasks/list",
        "GET /openapi/v1/collaboration/tasks/bbs/list",
    ],
    summary="Reject a malformed intake and preserve both direct task and BBS relay search results",
)
def test_rejected_intake(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    root = "/openapi/v1/collaboration/tasks"
    # Direct intake requires both the owner and an addressed Bot.
    call(
        "POST",
        root + "/execute",
        422,
        body={"owner_user_id": owner, "task_spec": {"goal": {"objective": owner}}},
    )
    e2e_recorder.expect(
        "no task for objective",
        call("GET", root + "/list", query={"keyword": owner}),
        [],
    )
    e2e_recorder.expect(
        "no relay for objective",
        call("GET", root + "/bbs/list", query={"search_word": owner})["items"],
        [],
    )


@e2e_case(
    id="BACKEND-COLLAB-003",
    suite="backend-task-feedback",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/feedback",
        "GET /openapi/v1/collaboration/tasks/feedback",
    ],
    summary="Reject an invalid feedback submission and keep the reporter search isolated",
)
def test_invalid_feedback(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    path = "/openapi/v1/collaboration/tasks/feedback"
    query = {"reporter_id": owner}
    before = call("GET", path, query=query)
    call(
        "POST",
        path,
        400,
        body={"reporter_id": owner, "module": "tasks", "content": "   "},
    )
    e2e_recorder.expect("empty reporter history", before, {"items": [], "total": 0})
    e2e_recorder.expect(
        "rejected feedback absent", call("GET", path, query=query), before
    )


@e2e_case(
    id="BACKEND-COLLAB-004",
    suite="backend-task-grants",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/grant",
        "POST /openapi/v1/collaboration/tasks/revoke",
    ],
    summary="Grant and revoke the disposable bot claim permission and verify repeated revocation preserves its identity",
)
def test_task_claim_grant(bot_path, api, sim_api, resource_registry, e2e_recorder):
    root = "/openapi/v1/collaboration/tasks"
    identity = bot_path.rsplit("/", 1)[1] + ":" + sim_api.staff_id
    body = {"bcs_bot_id": identity}
    granted = api("POST", root + "/grant", body=body)
    revoked = False

    def revoke():
        nonlocal revoked
        result = api("POST", root + "/revoke", body=body)
        assert result["grant_status"].lower() == "revoked"
        revoked = True
        return result

    def cleanup():
        if not revoked:
            revoke()

    resource_registry.register("claim grant", identity, cleanup)
    e2e_recorder.expect(
        "grant owner",
        (granted["bcs_bot_id"], granted["operator"]),
        (identity, sim_api.staff_id),
    )
    removed = revoke()
    e2e_recorder.expect(
        "revoked",
        (removed["bcs_bot_id"], removed["grant_status"].lower()),
        (identity, "revoked"),
    )
    e2e_recorder.expect("repeat revoke", revoke(), removed)


@e2e_case(
    id="BACKEND-COLLAB-005",
    suite="backend-risk-admission",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/bots/{bot_id}/public/risk-checks",
        "GET /openapi/v1/collaboration/bots/{bot_id}/public/risk-checks/current",
        "GET /openapi/v1/collaboration/bots/{bot_id}/public/risk-checks/{risk_check_id}",
        "POST /openapi/v1/collaboration/bots/{bot_id}/public/risk-checks/{risk_check_id}/refresh",
        "POST /openapi/v1/collaboration/bots/{bot_uuid}/public",
    ],
    summary="Reject inconsistent risk targets and preserve the private bot without a current visibility check",
)
def test_risk_admission(bot_path, api, sim_api, e2e_recorder):
    bot = bot_path.rsplit("/", 1)[1]
    entity = api("GET", bot_path)["entity_id"]
    e2e_recorder.expect("addressable bot", bool(entity), True)
    path = f"/openapi/v1/collaboration/bots/{bot}:{entity}/public"
    checks = path + "/risk-checks"
    q = {"public_scope": "user"}
    e2e_recorder.expect(
        "initially private check", api("GET", checks + "/current", **q), None
    )
    api(
        "POST",
        checks,
        422,
        body={**q, "visibility": "private", "client_request_id": sim_api.run_id},
    )
    missing = checks + "/" + sim_api.run_id
    api("GET", missing, 404)
    api("POST", missing + "/refresh", 404)
    api("POST", path, 422, body={**q, "visibility": "unknown"})
    e2e_recorder.expect(
        "no check scheduled", api("GET", checks + "/current", **q), None
    )


@e2e_case(
    id="BACKEND-COLLAB-006",
    suite="backend-collaboration-context",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/task/context_collab",
        "GET /openapi/v1/collaboration/task/context_collab/{collab_context_id}",
        "POST /openapi/v1/collaboration/task/context_collab/{collab_context_id}/events",
    ],
    summary="Compare the trunk and full history of an existing collaboration and reject an invalid append without advancing its version",
)
def test_context_version(api, baseline, sim_api, e2e_recorder):
    root = "/openapi/v1/collaboration/task/context_collab"
    cid = baseline("SIM_COLLAB_CONTEXT_ID")
    path = root + "/" + cid
    before = api("GET", path)
    trunk = api("GET", path, trunk_events=True)
    e2e_recorder.expect(
        "same head",
        (trunk["collab_context_id"], trunk["current_event"]["event_id"]),
        (cid, before["current_event"]["event_id"]),
    )
    full = [r["event_id"] for r in before["task_progress"]["events"]]
    chain = [r["event_id"] for r in trunk["task_progress"]["events"]]
    e2e_recorder.expect("trunk order", [i for i in full if i in set(chain)], chain)
    api(
        "POST",
        root,
        422,
        body={"objective": "Missing accountability", "method_kind": "task"},
    )
    api(
        "POST",
        path + "/events",
        422,
        body={
            "event_kind": "user_interaction.posted",
            "primitive_type": "Message",
            "visibility": "workspace",
            "expected_version": before["context_version"],
            "actor_ref": {
                "principal_type": "human",
                "principal_id": "other-" + sim_api.run_id,
            },
            "payload": {"message": "review"},
        },
    )
    after = api("GET", path)
    e2e_recorder.expect(
        "head unchanged",
        (after["context_version"], after["current_event"]["event_id"]),
        (before["context_version"], before["current_event"]["event_id"]),
    )


@e2e_case(
    id="BACKEND-COLLAB-007",
    suite="backend-task-configuration",
    layer="simulator",
    state="ready",
    covers=["POST /openapi/v1/collaboration/tasks/config/match"],
    summary="Match a known routing value and refuse a different candidate without exposing the stored rule",
)
def test_routing_match(api, sim_api, baseline, e2e_recorder):
    name = baseline("SIM_COLLAB_MATCH_CONFIG")
    value = baseline("SIM_COLLAB_MATCH_VALUE")
    path = "/openapi/v1/collaboration/tasks/config/match"
    for candidate, expected in ((value, True), ("absent-" + sim_api.run_id, False)):
        result = api("POST", path, body={"config_name": name, "value": candidate})
        e2e_recorder.expect("only match decision", result, {"matched": expected})


@e2e_case(
    id="BACKEND-COLLAB-008",
    suite="backend-task-grant-reconciliation",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/collaboration/tasks/bot-grants/reconcile",
        "POST /openapi/v1/collaboration/tasks/grant",
        "POST /openapi/v1/collaboration/tasks/revoke",
    ],
    summary="Preserve the disposable bot grant across reconciliation requested by a different owner",
)
def test_single_bot_reconciliation(
    bot_path, api, sim_api, binary_api, baseline, e2e_recorder, resource_registry
):
    import os
    from urllib.parse import quote

    import httpx

    baas_url = baseline("SIM_BAAS_URL").rstrip("/")
    root = "/openapi/v1/collaboration/tasks"
    bot = bot_path.rsplit("/", 1)[1]
    key = {"bcs_bot_id": bot + ":" + sim_api.staff_id}
    original = api("POST", root + "/grant", body=key)

    def remove():
        result = api("POST", root + "/revoke", body=key)
        assert result["grant_status"].lower() == "revoked"

    resource_registry.register("bot grant", bot, remove)
    prefix = quote(original["api_key_prefix"], safe="")
    cookie = binary_api.build_request("GET", root).headers["cookie"]

    def grants(client):
        response = client.get(f"/api/v1/api-keys/{prefix}/allowed-bots")
        assert response.status_code == 200, "BaaS grant policy is unreadable"
        return sorted(response.json()["data"]["allowed_bots"])

    other = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    assert other.staff_id != sim_api.staff_id
    with httpx.Client(
        base_url=baas_url,
        headers={"Cookie": cookie, "Referer": sim_api.referer_url},
        timeout=15,
        trust_env=False,
    ) as client:
        before = grants(client)
        e2e_recorder.expect("grant present in BaaS", key["bcs_bot_id"] in before, True)
        status, envelope = other.request(
            "POST", root + "/bot-grants/reconcile", body={"bot_id": bot}
        )
        e2e_recorder.expect(
            "request accepted under other owner",
            (status, envelope["data"]),
            (202, {"accepted": True}),
        )
        e2e_recorder.expect("same BaaS grant policy", grants(client), before)


@e2e_case(
    id="BACKEND-COLLAB-009",
    suite="backend-task-discovery",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/collaboration/tasks/by_session",
        "GET /openapi/v1/collaboration/tasks/list",
    ],
    summary="A fresh session and its owner's task list stay empty across discovery polling",
)
def test_empty_session_discovery(signed_api, e2e_recorder):
    call, owner = signed_api
    root = "/openapi/v1/collaboration/tasks"
    session_id = "unlinked-" + e2e_recorder.case_run_id
    for check in ("initial", "repeated"):
        e2e_recorder.expect(
            f"{check} unlinked session",
            call("GET", root + "/by_session", query={"session_id": session_id}),
            {"session_id": session_id, "items": [], "total": 0},
        )
        e2e_recorder.expect(
            f"{check} owner task list",
            call(
                "GET",
                root + "/list",
                query={"user_id": owner, "page": 1, "page_size": 10},
            ),
            {"items": [], "total": 0},
        )
