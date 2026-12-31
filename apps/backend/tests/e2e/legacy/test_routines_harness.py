"""Legacy scheduling, channels, approvals and diagnostics over public HTTP."""

import json

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked, rejected, track_personal_baas

R = "/api/cron"
CH = "/api/channels"
H = "/api/harness"
PC = "/api/desktop"


def channel(call, owner, bot_id, registry):
    body = {
        "type": "dingding",
        "identity_id": owner,
        "bind_bot_id": bot_id,
        "stage": "draft",
        "description": "Isolated channel",
        "config": {
            "client_id": "synthetic-client",
            "client_secret": "dummy",
        },
    }
    cid = checked(call("POST", CH, body=body))["id"]
    path = f"{CH}/{cid}"
    scope = {k: body[k] for k in ("type", "identity_id", "bind_bot_id")}

    def remove():
        checked(call("POST", path + "/delete"))
        # Legacy delete is soft: detail remains readable, active list excludes it.
        assert checked(call("GET", path))[0]["id"] == cid
        assert cid not in [r["id"] for r in checked(call("GET", CH, query=scope))]

    registry.register("inactive channel", str(cid), remove)
    return path, body, scope


@e2e_case(
    id="BACKEND-LEGACY-ROUTINES-003",
    suite="backend-legacy-routines",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/cron/admin/bots/{bot_id}/tasks",
        "POST /api/cron/admin/bots/{bot_id}/tasks/{task_id}/disable",
    ],
    summary="Reject non-admin cron inspection and disable before contacting any runtime",
)
def test_cron_admin(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    path = R + "/admin/bots/missing/tasks"
    rejected(call("GET", path, query={"runtime_stage": "verify"})[1], 403)
    rejected(
        call(
            "POST",
            path + "/missing/disable",
            body={"runtime_stage": "online", "reason": "isolated guard"},
        )[1],
        403,
    )
    call(
        "POST",
        path + "/missing/disable",
        422,
        body={"runtime_stage": "online", "reason": " "},
    )
    e2e_recorder.expect(
        "non-admin remains rejected",
        call("GET", path, query={"runtime_stage": "online"})[1]["error_code"],
        403,
    )


@e2e_case(
    id="BACKEND-LEGACY-CHANNELS-001",
    suite="backend-legacy-channels",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/channels",
        "POST /api/channels",
        "GET /api/channels/{channel_id}",
        "POST /api/channels/{channel_id}/update",
        "POST /api/channels/{channel_id}/delete",
    ],
    summary="Roundtrip inactive channel scope and preserve a synthetic secret on update",
)
def test_channel_crud(
    legacy_signed_api, projection_snapshot, resource_registry, e2e_recorder
):
    call, owner = legacy_signed_api
    bots, paths = [], []

    def absent():
        for resource in paths:
            call("GET", resource, 404)
        for bot in bots:
            rejected(call("GET", "/api/bots/" + bot, query={"owner_id": owner})[1], 404)

    # The isolated first Bot is protected from public deletion, and channels
    # have only soft deletion. Restore their local projection after HTTP cleanup.
    projection_snapshot(owner, absent)
    bid = checked(
        call(
            "POST",
            "/api/bots",
            body={"bot_name": owner, "bot_type": "desktop", "engine_type": "openclaw"},
        )
    )["bot"]["bot_id"]
    bots.append(bid)
    path, body, scope = channel(call, owner, bid, resource_registry)
    paths.append(path)
    checked(
        call(
            "POST",
            path + "/update",
            body={
                **body,
                "description": "Updated",
                "config": {"client_id": "synthetic-client"},
                "status": "0",
            },
        )
    )
    detail = checked(call("GET", path))[0]
    e2e_recorder.expect(
        "channel metadata",
        (
            detail["bind_bot_id"],
            detail["identity_id"],
            detail["stage"],
            detail["status"],
            detail["description"],
        ),
        (bid, owner, "draft", "0", "Updated"),
    )
    e2e_recorder.expect(
        "synthetic credential retained",
        detail["config"].get("client_secret") == body["config"]["client_secret"],
        True,
    )
    assert len(checked(call("GET", CH, query=scope))) == 1
    denied = call("GET", path, 403, actor="foreign-" + owner)[1]
    e2e_recorder.expect(
        "denial contains no config",
        "synthetic-placeholder" not in json.dumps(denied),
        True,
    )


@e2e_case(
    id="BACKEND-LEGACY-APPROVALS-001",
    suite="backend-legacy-approvals",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/approvals/modes",
        "POST /api/approvals/mode/get",
        "POST /api/approvals/mode/set",
    ],
    summary="Expose approval modes and reject invalid mode, foreign actor and unbound devices",
)
def test_approvals(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    root = "/api/approvals"
    e2e_recorder.expect(
        "display modes",
        [r["value"] for r in checked(call("GET", root + "/modes"))],
        ["approve", "on-miss", "never"],
    )
    payload = call(
        "POST", root + "/mode/get", body={"user_id": owner, "bot_id": "missing"}
    )[1]
    assert payload["success"] is False and payload["error"] and payload["data"] is None
    for actor, mode, fragment in (
        (owner, "invalid", "Invalid mode"),
        ("foreign", "approve", "无权修改"),
    ):
        row = call(
            "POST",
            root + "/mode/set",
            body={"user_id": actor, "mode": mode, "session_key": "isolated"},
        )[1]
        assert (
            row["success"] is False and fragment in row["error"] and row["data"] is None
        )


@e2e_case(
    id="BACKEND-LEGACY-HARNESS-001",
    suite="backend-legacy-harness",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/harness/templates",
        "POST /api/harness/templates",
        "GET /api/harness/templates/{template_id}",
        "PUT /api/harness/templates/{template_id}",
        "DELETE /api/harness/templates/{template_id}",
    ],
    summary="Create and edit a template, verify soft deletion, restore isolated snapshot and verify 404",
)
def test_templates(
    resource_registry, legacy_signed_api, projection_snapshot, e2e_recorder
):
    call, owner = legacy_signed_api
    ids = []

    def absent():
        for tid in ids:
            call("GET", H + f"/templates/{tid}", 404)

    projection_snapshot(owner, absent)
    call("POST", H + "/templates", 403, body={"name": owner, "description": "denied"})
    row = call(
        "POST",
        H + "/templates",
        actor="100000",
        body={"name": owner, "description": "before"},
    )[1]
    tid = row["id"]
    ids.append(tid)
    path = H + f"/templates/{tid}"
    call("PUT", path, 403, body={"description": "denied"})
    call("PUT", path, actor="100000", body={"description": "after"})
    e2e_recorder.expect(
        "updated description", call("GET", path)[1]["description"], "after"
    )
    assert tid in [
        r["id"]
        for r in call("GET", H + "/templates", query={"status": "active"})[1]["items"]
    ]
    call("DELETE", path, 403)
    call("DELETE", path, actor="100000")
    assert call("GET", path)[1]["status"] == "deprecated"
    assert tid not in [
        r["id"]
        for r in call("GET", H + "/templates", query={"status": "active"})[1]["items"]
    ]


@e2e_case(
    id="BACKEND-LEGACY-HARNESS-002",
    suite="backend-legacy-harness",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/harness/diagnose/records",
        "POST /api/harness/diagnose/records",
        "POST /api/harness/diagnose/records/offline-batch",
        "GET /api/harness/diagnose/recent",
        "GET /api/harness/diagnose/{scan_id}",
        "GET /api/harness/diagnose/{scan_id}/report",
    ],
    summary="Persist diagnostic batches and correlate IDs, reports and filtered history before snapshot cleanup",
)
def test_diagnostic_records(
    resource_registry, legacy_signed_api, projection_snapshot, e2e_recorder
):
    call, owner = legacy_signed_api
    scope = {"bot_id": owner, "entity_id": owner}
    ids = []

    def absent():
        assert call("GET", H + "/diagnose/records", query=scope)[1]["items"] == []
        for sid in ids:
            call("GET", H + f"/diagnose/{sid}", 404)
            call("GET", H + f"/diagnose/{sid}/report", 404)

    projection_snapshot(owner, absent)
    record = {
        "scan_dim": "任务理解力",
        "health_score": 96,
        "duration_ms": 2,
        "score_grade": "excellent",
        "scan_type": "full",
        "findings": "[]",
        "check_items": "[]",
        "findings_summary": "{}",
        "env": "dev",
    }
    created = call(
        "POST", H + "/diagnose/records", body={**scope, "records": [record]}
    )[1]
    ids.extend(created["ids"])
    assert created["total"] == 1
    for suffix in ("", "/report"):
        row = call("GET", H + f"/diagnose/{ids[0]}" + suffix)[1]
        e2e_recorder.expect(
            "persisted scope " + suffix,
            (row["scan_id"], row["bot_id"], row["entity_id"], row["status"]),
            (ids[0], owner, owner, "completed"),
        )
    recent = call("GET", H + "/diagnose/recent", query=scope)[1]
    assert recent["found"] is True and recent["scan_id"] == ids[0]
    off = {**record, "scan_type": "offline-" + owner}
    row = call(
        "POST", H + "/diagnose/records/offline-batch", body={**scope, "records": [off]}
    )[1]
    assert row["success"] is True and row["inserted"] == 1
    listed = call("GET", H + "/diagnose/records", query=scope)[1]
    ids[:] = [r["scan_id"] for r in listed["items"]]
    assert listed["total"] == 2
    call(
        "POST",
        H + "/diagnose/records/offline-batch",
        422,
        body={**scope, "records": [{**off, "health_score": 101}]},
    )


@e2e_case(
    id="BACKEND-LEGACY-HARNESS-003",
    suite="backend-legacy-harness",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/harness/admin/diagnose",
        "POST /api/harness/admin/apply",
        "GET /api/harness/patches",
        "POST /api/harness/generate-patches",
        "GET /api/harness/patch-records",
        "POST /api/harness/patch-records/{record_id}/rollback",
    ],
    summary="Reject admin and missing scan operations without creating patch records",
)
def test_patch_guards(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    scope = {"bot_id": owner, "entity_id": owner}
    before = call("GET", H + "/patch-records", query=scope)[1]["items"]
    for op in ("diagnose", "apply"):
        call("POST", H + "/admin/" + op, 403, body=scope)
    patches = call("GET", H + "/patches", query=scope)[1]
    assert patches["success"] is True
    call("POST", H + "/generate-patches", 404, body=scope)
    call("POST", H + "/patch-records/-1/rollback", 404, query={"entity_id": owner})
    e2e_recorder.expect(
        "patch records unchanged",
        call("GET", H + "/patch-records", query=scope)[1]["items"],
        before,
    )


@e2e_case(
    id="BACKEND-LEGACY-DESKTOP-001",
    suite="backend-legacy-desktop",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/desktop/devices",
        "GET /api/desktop/devices/{machine_id}/files",
        "GET /api/desktop/bots/{bot_uuid}/start-progress",
    ],
    summary="Read isolated desktop device discovery and explicit unavailable host/runtime boundaries",
)
def test_desktop_reads(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    row = call("GET", PC + "/devices")[1]
    rejected(row, 500)
    assert "查询设备列表失败:" in row["message"]
    for path in (PC + f"/devices/{owner}/files", PC + f"/bots/{owner}/start-progress"):
        row = call("GET", path)[1]
        e2e_recorder.expect(
            "unavailable desktop dependency",
            (row["success"], row.get("error_code")),
            (False, 500),
        )
        assert row.get("data") is None


@e2e_case(
    id="BACKEND-LEGACY-DESKTOP-002",
    suite="backend-legacy-desktop",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/desktop/bots",
        "POST /api/desktop/bots/auth-status",
        "POST /api/desktop/bots/{bot_id}/restart",
        "POST /api/desktop/bots/{bot_id}/open-folder",
        "DELETE /api/desktop/bots/{bot_id}",
    ],
    summary="Reject malformed creation and absent desktop Bots without allocating a runtime",
)
def test_desktop_writes(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    before = checked(call("GET", "/api/bots/by-owner"))["items"]
    call("POST", PC + "/bots", 422, body={"bot_name": owner})
    rejected(call("POST", PC + "/bots/auth-status", body={})[1], 400)
    for method, suffix in (
        ("POST", "/restart"),
        ("POST", "/open-folder"),
        ("DELETE", ""),
    ):
        rejected(
            call(
                method,
                PC + "/bots/" + owner + suffix,
                body={} if method == "POST" else None,
            )[1],
            404,
        )
    e2e_recorder.expect(
        "no Bot allocated", checked(call("GET", "/api/bots/by-owner"))["items"], before
    )


def live_call(legacy):
    def call(method, path, status=200, **kwargs):
        actual, payload = legacy(method, path, **kwargs)
        assert actual == status, f"legacy HTTP {actual}, expected {status}"
        return actual, payload

    return call


def live_bot(sim, registry, recorder):
    ids = track_personal_baas(sim, registry, recorder)
    status, _, bid = sim.create_bot_with_manifest(name_prefix="p3bc")
    if bid:
        ids.add(bid)
    recorder.expect("manifest accepted", status, 202)
    recorder.expect("Bot runtime ready", sim.wait_bot_terminal(bid), "READY")
    return bid


def live_cron(call, sim, bid, registry):
    scope = {
        "bot_id": bid,
        "owner_id": sim.staff_id,
        "runtime_stage": "draft",
        "operator_id": sim.staff_id,
    }
    row = checked(
        call(
            "POST",
            R,
            body={
                **scope,
                "name": "p3-" + sim.run_id,
                "schedule": "0 0 1 1 *",
                "timezone": "UTC",
                "command": "Reply OK",
                "enabled": False,
            },
        )
    )
    tid = row["id"]
    path = R + "/" + tid

    def remove():
        checked(call("DELETE", path, query=scope))
        missing = call("GET", path, query=scope)[1]
        assert missing.get("success") is False, "Deleted Cron must be absent"
        # The legacy relay wraps an Adapter HTTP error in business code 500.
        # Only its precise native 404 plus absence in the scoped list proves cleanup.
        assert missing.get("error_code") == 500
        prefix = "Adapter returned HTTP 404: "
        assert missing["message"].startswith(prefix)
        assert json.loads(missing["message"][len(prefix) :]) == {
            "detail": "Task not found"
        }
        assert missing.get("data") is None, "Deleted Cron has no task payload"
        assert tid not in [r["id"] for r in checked(call("GET", R, query=scope))]

    registry.register("Cron", tid, remove)
    return path, tid, scope


@e2e_case(
    id="BACKEND-LEGACY-ROUTINES-001",
    suite="backend-legacy-routines",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/cron",
        "POST /api/cron",
        "GET /api/cron/{task_id}",
        "PUT /api/cron/{task_id}",
        "DELETE /api/cron/{task_id}",
        "GET /api/cron/status",
        "GET /api/cron/running",
    ],
    summary="Create a distant schedule on an isolated runtime and correlate owner, stage, state and deletion",
)
def test_live_cron_crud(sim_api, legacy_api, resource_registry, e2e_recorder):
    bid = live_bot(sim_api, resource_registry, e2e_recorder)
    call = live_call(legacy_api)
    path, tid, scope = live_cron(call, sim_api, bid, resource_registry)
    name = "updated-" + sim_api.run_id
    checked(call("PUT", path, query=scope, body={"name": name, "enabled": True}))
    row = checked(call("GET", path, query=scope))
    e2e_recorder.expect(
        "saved schedule identity",
        (
            row["id"],
            row["name"],
            row["enabled"],
            row["bot"]["bot_id"],
            row["bot"]["owner_id"],
            row["runtime_stage"],
        ),
        (tid, name, True, bid, sim_api.staff_id, "draft"),
    )
    rows = checked(call("GET", R, query=scope))
    assert tid in [r["id"] for r in rows]
    assert checked(call("GET", R + "/running", query=scope)) == []
    checked(call("PUT", path, query=scope, body={"enabled": False}))
    assert checked(call("GET", path, query=scope))["enabled"] is False
    status = checked(
        call("GET", R + "/status", query={"bot_id": bid, "owner_id": sim_api.staff_id})
    )
    e2e_recorder.expect(
        "status reconciles persisted job count", status["job_count"], len(rows)
    )


@e2e_case(
    id="BACKEND-LEGACY-ROUTINES-002",
    suite="backend-legacy-routines",
    layer="simulator",
    state="ready",
    covers=["POST /api/cron/{task_id}/run", "GET /api/cron/{task_id}/runs"],
    summary="Trigger an isolated safe Cron command and observe its own successful terminal run",
)
def test_live_cron_run(sim_api, legacy_api, resource_registry, e2e_recorder):
    bid = live_bot(sim_api, resource_registry, e2e_recorder)
    call = live_call(legacy_api)
    path, tid, scope = live_cron(call, sim_api, bid, resource_registry)
    before = checked(call("GET", path + "/runs", query=scope))
    checked(call("POST", path + "/run", query={**scope, "force": True}, body={}))
    previous = {r["started_at_ms"] for r in before["runs"]}

    def finished():
        status, payload = legacy_api("GET", path + "/runs", query=scope)
        if status == 504 or (status == 200 and payload.get("error_code") == 504):
            return False, "history timed out"
        data = checked((status, payload))
        assert (data["bot_id"], data["owner_id"], data["runtime_stage"]) == (
            bid,
            sim_api.staff_id,
            "draft",
        )
        done = [
            r
            for r in data["runs"]
            if r["started_at_ms"] not in previous and r["finished_at_ms"]
        ]
        return bool(done), [(r["job_id"], r["status"]) for r in done]

    rows = sim_api.wait_until(
        finished, timeout=180, interval=5, desc="legacy Cron completed run"
    )
    e2e_recorder.expect(
        "successful correlated run",
        rows,
        [(tid, "ok")],
    )


@e2e_case(
    id="BACKEND-LEGACY-CHANNELS-002",
    suite="backend-legacy-channels",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/channels/{channel_id}/updateStatus",
        "GET /api/channels/openclaw-configs",
    ],
    summary="Toggle an isolated runtime channel and reconcile generated eval-disabled configuration with owner-only access",
)
def test_live_channel_status(sim_api, legacy_api, resource_registry, e2e_recorder):
    import os

    bid = live_bot(sim_api, resource_registry, e2e_recorder)
    call = live_call(legacy_api)
    path, body, _ = channel(call, sim_api.staff_id, bid, resource_registry)

    def disable():
        checked(call("POST", path + "/updateStatus", query={"status": "0"}))
        assert checked(call("GET", path))[0]["status"] == "0"

    resource_registry.register("disable runtime channel", path, disable)
    for state in ("1", "0"):
        checked(call("POST", path + "/updateStatus", query={"status": state}))
        e2e_recorder.expect(
            "runtime channel status " + state,
            checked(call("GET", path))[0]["status"],
            state,
        )
    _, configs = call(
        "GET",
        CH + "/openclaw-configs",
        query={"bot_id": bid, "owner_id": sim_api.staff_id},
    )
    parsed = {
        stage: json.loads(configs[stage]) for stage in ("verify", "online", "eval")
    }
    assert all(isinstance(value, dict) for value in parsed.values())
    assert parsed["eval"]["channels"]["dingtalk"]["enabled"] is False
    foreign = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    status, payload = foreign.request(
        "GET",
        CH + "/openclaw-configs",
        query={"bot_id": bid, "owner_id": sim_api.staff_id},
    )
    e2e_recorder.expect("owner-only config", status, 403)
    assert "synthetic-placeholder" not in json.dumps(payload)


@e2e_case(
    id="BACKEND-LEGACY-HARNESS-004",
    suite="backend-legacy-harness",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/harness/diagnose",
        "GET /api/harness/diagnose/dim-report",
        "GET /api/harness/diagnose/dim-history",
        "POST /api/harness/preview",
        "POST /api/harness/apply",
        "POST /api/harness/rollback",
    ],
    summary="Missing patches leave isolated Bot diagnostic history and reports unchanged; absent Bot scan is refused",
)
def test_live_harness_guards(sim_api, legacy_api, resource_registry, e2e_recorder):
    bid = live_bot(sim_api, resource_registry, e2e_recorder)
    call = live_call(legacy_api)
    import hashlib

    def file_hash():
        _, row = call(
            "GET", f"/api/identity/staff/{sim_api.staff_id}/bot/{bid}/SOUL.md"
        )
        assert (
            row["success"] is True
            and isinstance(row["content"], str)
            and row["content"]
        )
        return hashlib.sha256(row["content"].encode()).hexdigest()

    digest = file_hash()
    scope = {"bot_id": bid, "entity_id": sim_api.staff_id}
    before = {
        op: call("GET", H + "/diagnose/" + op, query=scope)[1]
        for op in ("dim-report", "dim-history")
    }
    for op, body in (
        ("preview", {"patch_id_list": [-1]}),
        ("apply", {"patch_id_list": [-1]}),
        ("rollback", {"patch_id": -1}),
    ):
        call("POST", H + "/" + op, 404, body={**scope, **body})
    call(
        "POST",
        H + "/diagnose",
        404,
        body={"bot_id": "missing-" + sim_api.run_id, "entity_id": sim_api.staff_id},
    )
    for op, expected in before.items():
        e2e_recorder.expect(
            "unchanged " + op,
            call("GET", H + "/diagnose/" + op, query=scope)[1],
            expected,
        )

    e2e_recorder.expect("SOUL bytes unchanged", file_hash(), digest)
