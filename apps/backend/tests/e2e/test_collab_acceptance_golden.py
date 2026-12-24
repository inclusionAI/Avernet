"""R7C2: cross-service acceptance and runtime readback for Routines, Todos and claim grants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-COLLAB-ACCEPTANCE-001",
    suite="backend-collab-acceptance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/routines",
        "GET /openapi/v1/bots/{bot_id}/routines",
        "GET /openapi/v1/bots/routines/all",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "PATCH /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "POST /openapi/v1/bots/{bot_id}/routines/{routine_id}/run",
        "GET /openapi/v1/bots/{bot_id}/routines/{routine_id}/runs",
        "DELETE /openapi/v1/bots/{bot_id}/routines/{routine_id}",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
    ],
    summary="Accept and update a Routine on the downstream engine, prove container execution via workspace receipt, then disarm and delete with 404 readback",
)
def test_routine_acceptance_and_runtime_projection(
    golden_bot_path, api, sim_api, resource_registry, e2e_recorder
):
    bot_path = golden_bot_path
    bot_id = bot_path.rsplit("/", 1)[1]
    root = bot_path + "/routines"
    owner_root = "/openapi/v1/bots/routines/all"
    resources = bot_path + "/resources"
    marker = unique_marker()
    receipt = "collab-acceptance-" + sim_api.run_id + ".txt"
    scheduled = datetime.now(UTC) + timedelta(hours=12)
    cron = f"{scheduled.minute} {scheduled.hour} * * *"
    initial_name = "acceptance-init-" + sim_api.run_id
    initial_command = f"Initial schedule probe {sim_api.run_id}; reply OK."
    updated_name = "acceptance-live-" + sim_api.run_id
    updated_command = (
        f"Use file tools to overwrite workspace file {receipt} with exactly {marker} "
        "without a newline. Overwrite the same file on every execution; never append. "
        "Then reply with the receipt code."
    )

    routine = api(
        "POST",
        root,
        201,
        body={
            "name": initial_name,
            "command": initial_command,
            "trigger": {"type": "schedule", "cron": cron},
            "timezone": "UTC",
            "timeout_secs": 120,
            "enabled": True,
        },
    )
    rid = routine["routine_id"]
    path = root + "/" + rid
    deleted = False

    def remove_routine():
        nonlocal deleted
        if not deleted:
            api("PATCH", path, body={"enabled": False})
            api("DELETE", path)
            deleted = True
        api("GET", path, 404)

    resource_registry.register("Acceptance Routine", rid, remove_routine)

    def remove_receipt():
        status, _ = sim_api.request(
            "DELETE", resources, query={"user_id": sim_api.staff_id, "path": receipt}
        )
        assert status in (200, 404), f"receipt deletion: HTTP {status}"
        api("GET", resources + "/stat", 404, path=receipt)

    # Register before triggering so a partial or delayed file write is always cleaned up.
    resource_registry.register("Acceptance Routine receipt", receipt, remove_receipt)

    detail = api("GET", path)
    e2e_recorder.expect(
        "downstream engine persisted initial schedule",
        (
            detail["routine_id"],
            detail["name"],
            detail["command"],
            detail["trigger"]["cron"],
            detail["timezone"],
            detail["enabled"],
        ),
        (rid, initial_name, initial_command, cron, "UTC", True),
    )

    bot_page = api("GET", root)
    e2e_recorder.expect(
        "bot routine listing has no failed targets", bot_page["failed_targets"], []
    )
    listed = [row for row in bot_page["items"] if row["routine_id"] == rid]
    e2e_recorder.expect(
        "downstream bot listing matches accepted routine",
        [(row["bot_id"], row["owner_id"], row["runtime_stage"]) for row in listed],
        [(bot_id, sim_api.staff_id, None)],
    )

    owner_items = api("GET", owner_root, page=1, page_size=100)["items"]
    e2e_recorder.expect(
        "owner fleet aggregate includes accepted routine",
        [row["name"] for row in owner_items if row["routine_id"] == rid],
        [initial_name],
    )

    def read_history():
        status, envelope = sim_api.request(
            "GET", path + "/runs", query={"user_id": sim_api.staff_id}
        )
        if status == 504:
            return None
        assert status == 200, f"GET {path}/runs: expected 200, got {status}"
        page = envelope["data"]
        assert page["failed_targets"] == []
        return page["items"]

    initial_runs = read_history()
    assert initial_runs is not None
    e2e_recorder.expect(
        "newly accepted routine has empty run history", initial_runs, []
    )

    api("PATCH", path, body={"name": updated_name, "command": updated_command})
    mutated = api("GET", path)
    e2e_recorder.expect(
        "downstream engine persisted updated routine projection",
        (
            mutated["name"],
            mutated["command"],
            mutated["trigger"]["cron"],
            mutated["enabled"],
        ),
        (updated_name, updated_command, cron, True),
    )

    accepted = api("POST", path + "/run")
    settled = False

    def finished():
        nonlocal settled
        rows = read_history()
        if rows is None:
            return False, "history returned HTTP 504"
        own = [row for row in rows if row["started_at"] and row["finished_at"]]
        settled = bool(own)
        return settled, own

    def settle():
        if not settled:
            sim_api.wait_until(
                finished, timeout=180, desc="Acceptance Routine run cleanup"
            )

    resource_registry.register("Acceptance Routine firing", accepted["run_id"], settle)
    e2e_recorder.expect(
        "manual trigger accepted by downstream engine",
        (accepted["routine_id"], accepted["status"]),
        (rid, "completed"),
    )

    rows = sim_api.wait_until(
        finished, timeout=180, interval=5, desc="Acceptance Routine execution history"
    )
    e2e_recorder.expect(
        "downstream engine recorded successful execution",
        [(row["routine_id"], row["status"]) for row in rows],
        [(rid, "ok")],
    )
    e2e_recorder.expect(
        "execution carries real start and finish timestamps",
        bool(rows[0]["started_at"] and rows[0]["finished_at"]),
        True,
    )

    stat = api("GET", resources + "/stat", path=receipt)
    e2e_recorder.expect(
        "container workspace receipt byte size",
        stat["size"],
        len(marker.encode()),
    )
    e2e_recorder.expect(
        "container workspace receipt exact marker",
        api("GET", resources + "/preview", path=receipt)["content"],
        marker,
    )

    api("PATCH", path, body={"enabled": False})
    disarmed = api("GET", path)
    e2e_recorder.expect(
        "disarmed routine preserves instruction on downstream engine",
        (disarmed["enabled"], disarmed["command"]),
        (False, updated_command),
    )
    after_disarm_runs = read_history()
    assert after_disarm_runs is not None
    e2e_recorder.expect(
        "disarming does not trigger extra run", len(after_disarm_runs), 1
    )

    remove_routine()
    remove_receipt()
    e2e_recorder.expect(
        "deleted routine absent from bot listing",
        rid in [row["routine_id"] for row in api("GET", root)["items"]],
        False,
    )
    e2e_recorder.expect(
        "deleted routine absent from owner fleet listing",
        rid
        in [
            row["routine_id"]
            for row in api("GET", owner_root, page=1, page_size=100)["items"]
        ],
        False,
    )


@e2e_case(
    id="BACKEND-GOLDEN-COLLAB-ACCEPTANCE-002",
    suite="backend-collab-acceptance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/with-manifest",
        "GET /openapi/v1/bots/{bot_id}/with-manifest/status",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "POST /openapi/v1/collaboration/tasks/grant",
        "POST /openapi/v1/collaboration/tasks/revoke",
        "POST /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/stages",
        "GET /openapi/v1/collaboration/tasks/todos/{todo_id}/events",
        "POST /openapi/v1/collaboration/tasks/todos/{todo_id}/cancel",
    ],
    summary="Accept a Space Todo and task-claim grant for a live Bot, verify downstream engine and BaaS projections, then cancel and revoke to zero",
)
def test_todo_and_claim_grant_acceptance(
    api,
    binary_api,
    sim_api,
    simulator_space,
    baseline,
    resource_registry,
    e2e_recorder,
):
    baas_url = baseline("SIM_BAAS_URL").rstrip("/")
    space_id, _ = simulator_space

    status, _, bot_id = sim_api.create_bot_with_manifest(
        name_prefix="collab-todo", space_id=str(space_id)
    )
    e2e_recorder.expect("space bot manifest accepted", status, 202)
    e2e_recorder.expect(
        "space bot provisioned", sim_api.wait_bot_terminal(bot_id), "READY"
    )
    bot_path = f"/openapi/v1/bots/{bot_id}"

    def engine_running():
        code, envelope = sim_api.request(
            "GET", bot_path + "/engine/status", query={"user_id": sim_api.staff_id}
        )
        if code in (502, 503, 504):
            return False, code
        assert code == 200, f"engine status HTTP {code}"
        data = envelope["data"]
        return data["running"], data["engine"]

    e2e_recorder.expect(
        "addressed bot downstream engine running",
        sim_api.wait_until(engine_running, desc="collab bot engine running"),
        "openclaw",
    )

    tasks_root = "/openapi/v1/collaboration/tasks"
    todos_root = tasks_root + "/todos"
    bcs_bot_id = f"{bot_id}:{sim_api.staff_id}"
    grant_body = {"bcs_bot_id": bcs_bot_id}
    granted = api("POST", tasks_root + "/grant", body=grant_body)
    revoked = False

    def revoke_grant():
        nonlocal revoked
        if not revoked:
            result = api("POST", tasks_root + "/revoke", body=grant_body)
            assert result["grant_status"].lower() == "revoked"
            revoked = True

    resource_registry.register("Todo claim grant", bcs_bot_id, revoke_grant)
    e2e_recorder.expect(
        "claim grant accepted by backend",
        (granted["bcs_bot_id"], granted["operator"]),
        (bcs_bot_id, sim_api.staff_id),
    )

    prefix = quote(granted["api_key_prefix"], safe="")
    cookie = binary_api.build_request("GET", tasks_root).headers["cookie"]

    def read_baas_allowed_bots(client: httpx.Client) -> list[str]:
        response = client.get(f"/api/v1/api-keys/{prefix}/allowed-bots")
        assert response.status_code == 200, (
            f"BaaS allowed-bots readback HTTP {response.status_code}"
        )
        return sorted(response.json()["data"]["allowed_bots"])

    with httpx.Client(
        base_url=baas_url,
        headers={"Cookie": cookie, "Referer": sim_api.referer_url},
        timeout=15,
        trust_env=False,
    ) as baas_client:
        e2e_recorder.expect(
            "claim grant projected to BaaS allowed-bots",
            bcs_bot_id in read_baas_allowed_bots(baas_client),
            True,
        )

        title = "Acceptance Todo " + sim_api.run_id
        description = (
            "Verify cross-service Todo acceptance and cleanup " + sim_api.run_id
        )
        created = api(
            "POST",
            todos_root,
            201,
            body={
                "space_id": space_id,
                "title": title,
                "description": description,
                "bot_id": bot_id,
            },
        )
        todo_id = created["todo_id"]
        todo_path = f"{todos_root}/{todo_id}"
        cancelled = False

        def cancel_todo():
            nonlocal cancelled
            if not cancelled:
                result = api(
                    "POST",
                    todo_path + "/cancel",
                    body={"reason": "E2E acceptance cleanup"},
                )
                assert result["status"] == "cancelled"
                cancelled = True

        resource_registry.register("Acceptance Todo", todo_id, cancel_todo)

        detail = api("GET", todo_path)
        e2e_recorder.expect(
            "persisted Todo detail matches accepted request",
            (
                detail["todo_id"],
                detail["space_id"],
                detail["bot_id"],
                detail["title"],
                detail["description"],
                detail["status"],
                detail["owner_id"],
                detail["can_cancel"],
            ),
            (
                todo_id,
                space_id,
                bot_id,
                title,
                description,
                "not_started",
                sim_api.staff_id,
                True,
            ),
        )

        listed = api("GET", todos_root, space_id=space_id, keyword=title)
        e2e_recorder.expect(
            "accepted Todo visible in Space worklist",
            [(row["todo_id"], row["status"]) for row in listed["items"]],
            [(todo_id, "not_started")],
        )
        e2e_recorder.expect(
            "unstarted Todo has empty stage timeline",
            api("GET", todo_path + "/stages"),
            [],
        )
        e2e_recorder.expect(
            "unstarted Todo has empty runtime events",
            api("GET", todo_path + "/events"),
            [],
        )

        cancel_todo()
        after_cancel = api("GET", todo_path)
        e2e_recorder.expect(
            "cancelled Todo reaches terminal state",
            (after_cancel["status"], after_cancel["can_cancel"]),
            ("cancelled", False),
        )
        pending_page = api(
            "GET", todos_root, space_id=space_id, keyword=title, status="not_started"
        )
        e2e_recorder.expect(
            "no not_started Todo remains after cancel", pending_page["items"], []
        )

        revoke_grant()
        e2e_recorder.expect(
            "revoked claim grant removed from BaaS allowed-bots",
            bcs_bot_id in read_baas_allowed_bots(baas_client),
            False,
        )
