"""Legacy task contracts through real HTTP handlers and isolated projections."""

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.collaboration_support import (
    task_route_ready as task_route_ready,
    api as api,
    local_api as local_api,
    runtime_guard as runtime_guard,
    bot_path as bot_path,
)


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-001",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/collaboration/tasks/{task_id}",
        "GET /api/v1/collaboration/tasks/list",
        "GET /api/v1/collaboration/tasks/by_session",
        "GET /api/v1/collaboration/tasks/trajectory",
        "GET /api/v1/collaboration/tasks/dashboard",
    ],
    summary="Resolve a completed collaboration by its session, dashboard, trajectory and persisted task identifier",
)
def test_task_projections(local_api, completed_collaboration, e2e_recorder):
    call, _owner = local_api
    root = "/api/v1/collaboration/tasks"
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
    detail = call("GET", root + "/" + tid)
    e2e_recorder.expect(
        "task detail identity", [r["task_id"] for r in detail["tasks"]], [tid]
    )
    html = call(
        "GET",
        root + "/trajectory",
        query={"task_id": tid, "do_analysis": False, "display": "html"},
        raw=True,
    )
    e2e_recorder.expect(
        "HTML trajectory", "text/html" in html.headers["content-type"], True
    )
    graph = call("GET", root + "/dashboard", query={"task_id": tid})
    e2e_recorder.expect(
        "same execution", tid in [node["task_id"] for node in graph["tasks"]], True
    )


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-005",
    suite="backend-legacy-collaboration",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/v1/collaboration/tasks/grant",
        "POST /api/v1/collaboration/tasks/revoke",
    ],
    summary="Grant and revoke the disposable bot claim permission and verify repeated revocation preserves its identity",
)
def test_task_claim_grant(
    task_route_ready,
    runtime_guard,
    bot_path,
    api,
    sim_api,
    resource_registry,
    e2e_recorder,
):
    root = "/api/v1/collaboration/tasks"
    identity = bot_path.rsplit("/", 1)[1] + ":" + sim_api.staff_id
    body = {"bcs_bot_id": identity}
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
    granted = api("POST", root + "/grant", body=body)
    repeated = api("POST", root + "/grant", body=body)
    e2e_recorder.expect(
        "grant idempotency", repeated["grant_status"], granted["grant_status"]
    )
    outsider = sim_api.clone_as(staff_id="002")
    for action in ("grant", "revoke"):
        status, payload = outsider.request(
            "POST", root + "/" + action, query={"user_id": outsider.staff_id}, body=body
        )
        e2e_recorder.expect("nonowner refused " + action, status, 403)
        e2e_recorder.expect("nonowner has no grant payload", payload.get("data"), None)
    e2e_recorder.expect(
        "grant preserved",
        api("POST", root + "/grant", body=body)["grant_status"],
        granted["grant_status"],
    )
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
    id="BACKEND-LEGACY-COLLABORATION-006",
    suite="backend-legacy-collaboration",
    layer="simulator",
    state="draft",
    covers=["POST /api/v1/collaboration/tasks/config/match"],
    summary="Match a known routing value and refuse a different candidate without exposing the stored rule",
)
def test_routing_match(api, sim_api, baseline, e2e_recorder):
    name = baseline("SIM_COLLAB_MATCH_CONFIG")
    value = baseline("SIM_COLLAB_MATCH_VALUE")
    path = "/api/v1/collaboration/tasks/config/match"
    for candidate, expected in ((value, True), ("absent-" + sim_api.run_id, False)):
        result = api("POST", path, body={"config_name": name, "value": candidate})
        e2e_recorder.expect("only match decision", result, {"matched": expected})


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-007",
    suite="backend-legacy-collaboration",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/v1/collaboration/task/context_collab",
        "GET /api/v1/collaboration/task/context_collab/{collab_context_id}",
        "POST /api/v1/collaboration/task/context_collab/{collab_context_id}/events",
    ],
    summary="Compare the trunk and full history of an existing collaboration and reject an invalid append without advancing its version",
)
def test_context_version(api, baseline, sim_api, e2e_recorder):
    root = "/api/v1/collaboration/task/context_collab"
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
    id="BACKEND-LEGACY-COLLABORATION-002",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/intake",
        "POST /api/v1/collaboration/tasks/start",
        "POST /api/v1/collaboration/tasks/execute",
    ],
    summary="Reject resuming or starting a missing intake and malformed execution without creating tasks",
)
def test_intake_admission(local_api, resource_registry, e2e_recorder):
    call, owner = local_api
    root = "/api/v1/collaboration/tasks"
    sid = "missing-" + e2e_recorder.case_run_id
    response = call(
        "POST",
        root + "/intake",
        409,
        body={"action": "RESUME"},
        headers={"X-Task-Intake-Session-ID": sid},
        raw=True,
    )
    e2e_recorder.expect(
        "missing intake", response.json()["message"], "Illegal state transition"
    )
    call("POST", root + "/start", 409, body={"session_id": sid})
    call(
        "POST",
        root + "/execute",
        422,
        body={"owner_user_id": owner, "task_spec": {"goal": {"objective": owner}}},
    )
    e2e_recorder.expect(
        "no task created", call("GET", root + "/list", query={"keyword": owner}), []
    )


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-003",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/artifacts",
        "GET /api/v1/collaboration/tasks/artifacts",
        "POST /api/v1/collaboration/tasks/result_writeback",
    ],
    summary="Replay a text artifact once and reject writeback from an undispatched root without altering its graph",
)
def test_artifact_replay(
    local_api, completed_collaboration, resource_registry, e2e_recorder
):
    call, _ = local_api
    tid, _sid = completed_collaboration
    root = "/api/v1/collaboration/tasks"
    body = {
        "task_id": tid,
        "node_id": tid,
        "attempt": 0,
        "artifact_kind": "text",
        "artifact_name": "result",
        "text_content": {"text": "Persisted result"},
    }
    first = call("POST", root + "/artifacts", body=body)
    replay = call("POST", root + "/artifacts", body=body)
    e2e_recorder.expect("same artifact", replay["artifact_id"], first["artifact_id"])
    rows = call("GET", root + "/artifacts", query={"task_id": tid})
    e2e_recorder.expect(
        "single result", [r["artifact_id"] for r in rows], [first["artifact_id"]]
    )
    graph = call("GET", root + "/dashboard", query={"task_id": tid})
    call(
        "POST",
        root + "/result_writeback",
        409,
        body={"task_id": tid, "message": "No dispatch"},
    )
    e2e_recorder.expect(
        "graph preserved",
        call("GET", root + "/dashboard", query={"task_id": tid}),
        graph,
    )
    e2e_recorder.expect(
        "artifacts preserved",
        call("GET", root + "/artifacts", query={"task_id": tid}),
        rows,
    )


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-004",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/feedback",
        "GET /api/v1/collaboration/tasks/feedback",
    ],
    summary="Persist feedback under exact reporter and module filters then restore the isolated projection",
)
def test_feedback(local_api, projection_snapshot, resource_registry, e2e_recorder):
    call, owner = local_api
    path = "/api/v1/collaboration/tasks/feedback"
    q = {"reporter_id": owner, "module": "tasks"}

    def absent():
        assert call("GET", path, query=q) == {"items": [], "total": 0}

    projection_snapshot(owner, absent)
    call("POST", path, 400, body={**q, "content": "   "})
    created = call("POST", path, 201, body={**q, "content": "Read back this feedback"})
    page = call("GET", path, query={**q, "page": 1, "page_size": 1})
    e2e_recorder.expect(
        "one feedback", (page["total"], page["items"][0]["id"]), (1, created["id"])
    )
    e2e_recorder.expect(
        "module isolation",
        call("GET", path, query={**q, "module": "other"})["total"],
        0,
    )
    e2e_recorder.expect(
        "reporter isolation",
        call("GET", path, query={**q, "reporter_id": owner + "-other"})["total"],
        0,
    )


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-008",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/tasks/discovery/tasks",
        "GET /api/v1/collaboration/tasks/discovery/status",
        "DELETE /api/v1/collaboration/tasks/discovery/tasks",
    ],
    summary="Upsert the same discovered task twice and clear only the exclusive SQLite pool",
)
def test_discovery_upsert(
    local_api, projection_snapshot, resource_registry, e2e_recorder
):
    call, owner = local_api
    root = "/api/v1/collaboration/tasks/discovery"

    def empty():
        assert call("GET", root + "/status")["tasks"] == []

    projection_snapshot(owner, empty)
    empty()

    def clear():
        call("DELETE", root + "/tasks")
        empty()

    resource_registry.register("exclusive discovery pool", owner, clear)
    for title in ("Initial", "Updated"):
        result = call(
            "POST",
            root + "/tasks",
            body={
                "tasks": [
                    {
                        "task_id": owner,
                        "bot_id": owner,
                        "owner_id": owner,
                        "title": title,
                        "dt": "20261211",
                        "status": "pending",
                        "priority": "P1",
                    }
                ]
            },
        )
        e2e_recorder.expect("one row written", result["written"], 1)
    result = call("GET", root + "/status")
    e2e_recorder.expect(
        "one updated undiscovered task",
        [(r["task_id"], r["project_name"], r["discovered"]) for r in result["tasks"]],
        [(owner, "Updated", False)],
    )
    clear()


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-009",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/collaboration/task/dsl/commands",
        "POST /api/v1/collaboration/task/dsl/artifacts",
        "POST /api/v1/collaboration/task/context/commands",
        "POST /api/v1/collaboration/task/context/artifacts",
    ],
    summary="Reject invalid DSL events, missing correlation fields and independent size limits without new artifacts",
)
def test_dsl_admission(
    local_api, completed_collaboration, resource_registry, e2e_recorder
):
    call, _ = local_api
    tid, _sid = completed_collaboration
    roots = (
        "/api/v1/collaboration/task/dsl",
        "/api/v1/collaboration/task/context",
    )
    artifacts = "/api/v1/collaboration/tasks/artifacts"
    graph_path = "/api/v1/collaboration/tasks/" + tid
    before = call("GET", graph_path)
    identity = {
        "collet_id": 1,
        "bot_id": "fixture",
        "task_id": tid,
        "attempt_id": "fixture",
        "request_id": e2e_recorder.case_run_id,
    }
    for root in roots:
        call(
            "POST",
            root + "/commands",
            422,
            body={**identity, "event": "unknown", "payload": {}},
        )
        call(
            "POST",
            root + "/commands",
            422,
            body={"event": "report_final", "payload": {}},
        )
        call(
            "POST",
            root + "/commands",
            413,
            body={
                **identity,
                "event": "report_final",
                "payload": {"message": "x" * 66000},
            },
        )
        call(
            "POST",
            root + "/artifacts",
            422,
            body={**identity, "name": "result", "content": "x" * 32769},
        )
        call("POST", root + "/artifacts", 422, body={"name": "result", "content": "x"})
        call(
            "POST",
            root + "/artifacts",
            413,
            body={**identity, "name": "result", "content": "x" * 66000},
        )
    e2e_recorder.expect("graph unchanged", call("GET", graph_path), before)
    e2e_recorder.expect(
        "no artifact inserted", call("GET", artifacts, query={"task_id": tid}), []
    )


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-010",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=[
        "PATCH /api/v1/collaboration/task/context_collab/collaboration_templates/{template_record_id}"
    ],
    summary="Maintain a collaboration template without authentication while preserving revision CAS",
)
def test_collaboration_template_maintenance(
    world,
    projection_snapshot,
    resource_registry,
    backend_client,
    e2e_recorder,
):
    from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
        ActorContext,
        actor_context_scope,
    )
    from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
        PrincipalRef,
    )
    from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.service import (
        DslProductRuntime,
    )

    template_record_id: int | None = None

    def restored_store_has_no_template():
        if template_record_id is None:
            return
        path = (
            "/api/v1/collaboration/task/context_collab/collaboration_templates/"
            + str(template_record_id)
        )
        assert (
            backend_client.patch(
                path, json={"expected_revision": 1, "description": "restored"}
            ).status_code
            == 404
        )

    projection_snapshot(
        "collaboration-template-maintenance", restored_store_has_no_template
    )

    runtime = world.get(DslProductRuntime)
    actor = ActorContext(
        PrincipalRef("human", "template-maintenance-seeder"), "service_api_e2e"
    )
    with actor_context_scope(actor):
        template_ids = runtime.templates.install_system(actor)
    assert template_ids
    template_record_id = template_ids[0]
    path = "/api/v1/collaboration/task/context_collab/collaboration_templates/" + str(
        template_record_id
    )

    updated = backend_client.patch(
        path,
        json={"expected_revision": 1, "description": "maintenance description"},
    )
    assert updated.status_code == 200, updated.text
    result = updated.json()["data"]
    e2e_recorder.expect(
        "template updated", result["template_record_id"], template_record_id
    )
    e2e_recorder.expect("revision advanced", result["revision"], 2)

    stale = backend_client.patch(
        path,
        json={"expected_revision": 1, "description": "stale maintenance description"},
    )
    e2e_recorder.expect("stale revision rejected", stale.status_code, 409)


@e2e_case(
    id="BACKEND-LEGACY-COLLABORATION-011",
    suite="backend-legacy-collaboration",
    layer="service-api",
    state="ready",
    covers=["POST /api/v1/collaboration/task/context_collab/collaboration_templates"],
    summary="Create a product-custom collaboration template without authentication, replay it idempotently, and reject a same-version digest conflict",
)
def test_collaboration_template_creation(
    projection_snapshot,
    resource_registry,
    backend_client,
    e2e_recorder,
):
    root = "/api/v1/collaboration/task/context_collab/collaboration_templates"
    template_record_id: int | None = None

    def restored_store_has_no_template():
        if template_record_id is None:
            return
        response = backend_client.patch(
            f"{root}/{template_record_id}",
            json={"expected_revision": 1, "description": "restored"},
        )
        assert response.status_code == 404, response.text

    projection_snapshot(
        "collaboration-template-creation", restored_store_has_no_template
    )

    body = {
        "template_key": "custom-e2e",
        "template_version": "1",
        "owner_product_key": "todo",
        "name": "Custom E2E template",
        "description": "Created by the internal collaboration-template E2E case.",
        "dsl": 'single(candidates=["bot-a"])',
        "parameter_schema": {"parameters": {}},
        "required_capabilities": [],
    }
    created_response = backend_client.post(root, json=body)
    assert created_response.status_code == 201, created_response.text
    created = created_response.json()["data"]
    template_record_id = created["template_record_id"]
    e2e_recorder.expect(
        "template draft created",
        (created["template_record_id"], created["revision"], created["created"]),
        (template_record_id, 1, True),
    )

    replay_response = backend_client.post(root, json=body)
    assert replay_response.status_code == 200, replay_response.text
    e2e_recorder.expect(
        "exact draft replay",
        replay_response.json()["data"],
        {
            "template_record_id": template_record_id,
            "revision": 1,
            "definition_digest": created["definition_digest"],
            "created": False,
        },
    )

    conflicting_response = backend_client.post(
        root,
        json={**body, "dsl": 'single(candidates=["different-bot"])'},
    )
    e2e_recorder.expect(
        "same-version digest conflict", conflicting_response.status_code, 409
    )
