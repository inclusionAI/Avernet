"""Legacy service-Bot publication contracts through public HTTP only."""

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.publication_support import http_publication as http_publication


P = "/api/service-bot/publish"
S = "/api/service-bot"
MISSING = 2147483647


def rejected(payload, code):
    assert payload["success"] is False
    assert payload["error_code"] == code
    assert payload["data"] is None


def validation(payload, field):
    assert any(field in error["loc"] for error in payload["detail"])


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-001", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["GET /api/service-bot/publish/{publish_id}",
            "GET /api/service-bot/publish/{publish_id}/engine-config",
            "GET /api/service-bot/publish/{bot_id}/binding"],
    summary="Missing publication and binding expose no record or engine configuration",
)
def test_missing_publication(legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    for path in (f"{P}/{MISSING}", f"{P}/{MISSING}/engine-config"):
        _, payload = call("GET", path)
        rejected(payload, 404)
        e2e_recorder.expect("no publication projection", payload["data"], None)
    _, invalid = call("GET", P + "/missing/binding", 422)
    validation(invalid, "owner_id")
    validation(invalid, "stage")
    _, binding = call("GET", P + "/missing/binding", query={"owner_id": owner, "stage": "draft"})
    rejected(binding, 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-002", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/build", "GET /api/service-bot/read-only/tree",
            "GET /api/service-bot/rsync-excludes"],
    summary="Build rejects invalid replicas and missing Bot without migration artifacts",
)
def test_missing_build(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    _, invalid = call("POST", S + "/build", 422, body={"bot_id": "missing", "device_count": 0})
    validation(invalid, "device_count")
    _, build = call("POST", S + "/build", body={"bot_id": "missing", "version": "v1"})
    rejected(build, 500)  # Current legacy handler maps BotNotFoundError to 500.
    e2e_recorder.expect("no migration", build["data"], None)
    query = {"bot_id": "missing", "owner_id": owner}
    _, tree = call("GET", S + "/read-only/tree", query={**query, "path": "../escape"})
    rejected(tree, 400)
    for path in ("/read-only/tree", "/rsync-excludes"):
        _, payload = call("GET", S + path, query=query)
        rejected(payload, 500 if path == "/read-only/tree" else 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-003", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["GET /api/service-bot/publish/ops/build-ignore",
            "POST /api/service-bot/publish/ops/build-ignore",
            "GET /api/service-bot/publish/ops/publish-ignore",
            "POST /api/service-bot/publish/ops/publish-ignore",
            "GET /api/service-bot/publish/ops/file-count"],
    summary="Ignore and count DTOs reject extra fields, invalid modes and missing targets",
)
def test_missing_ignore(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    locator = {"bot_id": "missing", "entity_id": owner}
    for kind in ("build-ignore", "publish-ignore"):
        data = {**locator, **({"stage": "draft"} if kind == "publish-ignore" else {})}
        body = {**data, "operation": "add", "path": "e2e-missing"}
        _, invalid = call("POST", P + "/ops/" + kind, 422, body={**body, "extra": True})
        validation(invalid, "extra")
        _, invalid = call("POST", P + "/ops/" + kind, 422, body={**body, "operation": "replace"})
        validation(invalid, "operation")
        for method in ("POST", "GET"):
            _, result = call(method, P + "/ops/" + kind, body=body if method == "POST" else None, query=data)
            rejected(result, 409)
            e2e_recorder.expect("no ignored resource", result["data"], None)
    query = {**locator, "stage": "draft", "path": "workspace"}
    for field, value in (("count_mode", "invalid"), ("timeout_seconds", 0), ("stage", "eval")):
        _, invalid = call("GET", P + "/ops/file-count", 422, query={**query, field: value})
        validation(invalid, field)
    _, result = call("GET", P + "/ops/file-count", query=query)
    rejected(result, 409)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-004", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/{publish_id}/status",
            "POST /api/service-bot/publish/{publish_id}/check_approval"],
    summary="Status and approval validate required fields before refusing an absent publication",
)
def test_missing_status(legacy_signed_api, resource_registry, e2e_recorder):
    call, _ = legacy_signed_api
    path = f"{P}/{MISSING}"
    body = {"target_status": "draft", "source_status": "draft"}
    _, invalid = call("POST", path + "/status", 422, body=body)
    validation(invalid, "failed_status")
    _, invalid = call("POST", path + "/check_approval", 422, body={"action": "invalid"})
    validation(invalid, "action")
    for action, body in (("status", {**body, "failed_status": "failed"}), ("check_approval", {"action": "online"})):
        _, payload = call("POST", path + "/" + action, body=body)
        rejected(payload, 500 if action == "status" else 404)
    _, result = call("GET", path)
    e2e_recorder.expect("no record created", result["data"], None)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-005", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["GET /api/service-bot/publish/{publish_id}/restart_for_others",
            "POST /api/service-bot/publish/{publish_id}/retry_for_others",
            "POST /api/service-bot/publish/upgrade_bot_type_for_others",
            "POST /api/service-bot/publish/update_bot_type_for_others"],
    summary="Non-admin cannot restart, retry or convert another owner's Bot",
)
def test_admin_denials(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    body = {"bot_id": "missing", "owner_id": "other-" + owner, "bot_type": "service"}
    for method, suffix, request in (
        ("GET", f"/{MISSING}/restart_for_others", None),
        ("POST", f"/{MISSING}/retry_for_others", None),
        ("POST", "/upgrade_bot_type_for_others", body),
        ("POST", "/update_bot_type_for_others", body),
    ):
        _, payload = call(method, P + suffix, body=request)
        rejected(payload, 403)
        e2e_recorder.expect("admin result absent", payload["data"], None)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-006", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/approval_callback"],
    summary="Form approval callbacks reject invalid and absent publication IDs",
)
def test_approval_form(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    for publish_id, message in (("not-an-int", "Invalid publish_id: not-an-int"), (str(MISSING), f"Publish not found: {MISSING}")):
        _, payload = call("POST", P + "/approval_callback", data={
            "publish_id": publish_id, "action": "online", "applicant": owner,
            "globalUniqueId": "missing", "lastOperate": "PASS",
        })
        e2e_recorder.expect("callback failure", payload["success"], False)
        e2e_recorder.expect("callback reason", payload["message"], message)
        assert set(payload) == {"success", "message"}


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-007", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/create_first_publish",
            "POST /api/service-bot/publish/upgrade_bot_type",
            "POST /api/service-bot/publish/update_bot_type"],
    summary="Absent Bot cannot acquire a first publication or change its type",
)
def test_missing_conversion(legacy_signed_api, resource_registry, e2e_recorder):
    call, _ = legacy_signed_api
    for suffix, body, field in (
        ("create_first_publish", {"bot_id": "missing", "name": "missing"}, "name"),
        ("upgrade_bot_type", {"bot_id": "missing"}, "bot_id"),
        ("update_bot_type", {"bot_id": "missing", "bot_type": "service"}, "bot_type"),
    ):
        _, invalid = call("POST", P + "/" + suffix, 422, body={k: v for k, v in body.items() if k != field})
        validation(invalid, field)
        _, result = call("POST", P + "/" + suffix, body=body)
        rejected(result, 404)
        e2e_recorder.expect("no conversion", result["data"], None)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-008", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/{publish_id}/sync",
            "POST /api/service-bot/publish/{publish_id}/scale/status",
            "POST /api/service-bot/publish/{publish_id}/restart_status"],
    summary="Absent publication cannot project workflow, replicas or restart progress",
)
def test_missing_progress(legacy_signed_api, resource_registry, e2e_recorder):
    call, _ = legacy_signed_api
    for suffix in ("sync", "scale/status", "restart_status"):
        _, result = call("POST", f"{P}/{MISSING}/{suffix}")
        rejected(result, 404)
        e2e_recorder.expect("workflow absent", result["data"], None)
    _, result = call("GET", f"{P}/{MISSING}")
    rejected(result, 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-009", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/process",
            "POST /api/service-bot/publish/{publish_id}/sync",
            "GET /api/service-bot/publish/{publish_id}",
            "GET /api/service-bot/publish/{bot_id}/binding",
            "POST /api/service-bot/publish/{publish_id}/check_approval"],
    summary="Legacy process advances a healthy draft through verify to online with matching bindings",
)
def test_legacy_release(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    draft = j.create()
    for action in ("online", "offline"):
        _, result = j.legacy("POST", f"{P}/{draft['publication_id']}/check_approval", body={"action": action})
        rejected(result, 400)
        assert "draft" in result["message"]
    verifying = j.advance(draft, "validating")
    verify = j.binding("verify")
    e2e_recorder.expect("verify publication binding", verify["publish_id"], draft["publication_id"])
    e2e_recorder.expect("verify version", verifying["version"], draft["version"])
    online = j.advance(draft, "success")
    binding = j.binding("online")
    e2e_recorder.expect("online publication binding", binding["publish_id"], draft["publication_id"])
    e2e_recorder.expect("same version online", online["version"], draft["version"])
    instances = j.healthy(1)
    assert len(instances) == 1 and instances[0]["status"] == "healthy"


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-010", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/build", "GET /api/service-bot/read-only/tree",
            "GET /api/service-bot/rsync-excludes", "GET /api/service-bot/publish/ops/build-ignore",
            "POST /api/service-bot/publish/ops/build-ignore", "GET /api/service-bot/publish/ops/publish-ignore",
            "POST /api/service-bot/publish/ops/publish-ignore", "GET /api/service-bot/publish/ops/file-count"],
    summary="Draft files, build exclusions and current-instance exclusions round trip with exact counts",
)
def test_build_and_ignore(http_publication, binary_api, resource_registry, e2e_recorder):
    j = http_publication
    draft = j.create()
    resources = j.bot + "/resources"
    directory = "legacy-" + j.sim.run_id
    j.api("POST", resources + "/mkdir", 201, path=directory)

    def remove_files():
        j.api("DELETE", resources, path=directory)
        j.api("GET", resources + "/stat", 404, path=directory)

    resource_registry.register("draft files", directory, remove_files)
    uploaded = binary_api.post(resources + "/upload", params={"path": directory + "/note.txt"},
                               content=b"legacy build bytes", headers={"Content-Type": "application/octet-stream"})
    e2e_recorder.expect("uploaded file", uploaded.status_code, 201)
    e2e_recorder.expect("uploaded exact content", j.api("GET", resources + "/preview", path=directory + "/note.txt")["content"], "legacy build bytes")
    owner = {"bot_id": j.bot_id, "owner_id": j.sim.staff_id}
    _, tree = j.legacy("GET", S + "/read-only/tree", query=owner)
    assert tree["success"] is True and isinstance(tree["data"]["default_rules"], list)
    _, excludes = j.legacy("GET", S + "/rsync-excludes", query=owner)
    e2e_recorder.expect("rsync identity", excludes["data"]["bot_id"], j.bot_id)
    locator = {"bot_id": j.bot_id, "entity_id": j.sim.staff_id}
    # Public mkdir persists a .keep marker; raw counts include hidden files.
    e2e_recorder.expect("directory marker exists", j.api("GET", resources + "/stat", path=directory + "/.keep")["size"], 0)
    path = "workspace/" + directory
    for kind in ("build-ignore", "publish-ignore"):
        query = {**locator, **({"stage": "draft"} if kind == "publish-ignore" else {})}
        suffix = "/ops/" + kind

        def remove_rule(suffix=suffix, query=query):
            j.call("POST", suffix, body={**query, "operation": "remove", "path": path})
            readback = j.call("GET", suffix, query=query)
            rows = readback["results"] if "results" in readback else [readback]
            assert all(path not in row["paths"] for row in rows)

        # Register before sending the rule mutation, including partial instance writes.
        resource_registry.register(kind, path, remove_rule)
        changed = j.call("POST", suffix, body={**query, "operation": "add", "path": path})
        e2e_recorder.expect("ignore operation success", changed["success"], True)
        readback = j.call("GET", suffix, query=query)
        rows = readback["results"] if "results" in readback else [readback]
        assert rows and all(path in row["paths"] for row in rows)
        if kind == "build-ignore":
            counts = {}
            for mode in ("raw", "effective"):
                counted = j.call("GET", "/ops/file-count", query={
                    **locator, "stage": "draft", "path": path,
                    "timeout_seconds": 30, "count_mode": mode,
                })
                counts[mode] = [row["file_count"] for row in counted["results"]]
            e2e_recorder.expect("build exclusions affect effective count only", counts, {"raw": [2], "effective": [0]})
        remove_rule()
    counted = j.call("GET", "/ops/file-count", query={**locator, "stage": "draft", "path": path, "timeout_seconds": 30})
    assert counted["results"] and all(row["file_count"] == 2 for row in counted["results"])
    _, built = j.legacy("POST", S + "/build", body={"bot_id": j.bot_id, "version": str(draft["version"])})
    e2e_recorder.expect("build success", built["success"], True)
    e2e_recorder.expect("build and configuration stages succeeded",
        (built["data"]["success"], built["data"]["mcp_success"], built["data"]["openclaw_configs_success"]),
        (True, True, True))
    assert built["data"]["migration_path"]


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-011", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/update-service-bot-config",
            "POST /api/service-bot/publish/{publish_id}/scale",
            "POST /api/service-bot/publish/{publish_id}/scale/status"],
    summary="Legacy scale reads back two distinct healthy online instances and settles its workflow",
)
def test_legacy_scale(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    live = j.release(j.create())
    config = j.call("POST", "/update-service-bot-config", body={"bot_id": j.bot_id,
                    "owner_id": j.sim.staff_id, "config_update": {"device_count": 2}})
    e2e_recorder.expect("desired replicas", config["service_bot_config"]["device_count"], 2)
    result = j.call("POST", f"/{live['publication_id']}/scale")
    e2e_recorder.expect("scale desired replicas", result["target_count"], 2)
    progress = j.workflow(result["baas_publish_id"])
    e2e_recorder.expect("scale no shortfall", progress["replica_shortfall"], 0)
    status = j.call("POST", f"/{live['publication_id']}/scale/status")
    assert status["publish_id"] == live["publication_id"]
    instances = j.healthy(2)
    assert len({row["id"] for row in instances}) == 2


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-012", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/upgrade",
            "GET /api/service-bot/publish/{publish_id}/can-rollback",
            "POST /api/service-bot/publish/{publish_id}/rollback"],
    summary="Legacy upgrade publishes a successor and rollback restores its live predecessor",
)
def test_legacy_upgrade_rollback(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    v1 = j.release(j.create())
    j.healthy(1)
    prior = j.api("GET", f"{j.lifecycle}/{v1['publication_id']}/progress")["publish_id"]
    draft_handle = j.binding("draft")["device_id"]
    prior_workflows = {row["id"] for row in j.baas.get(f"/api/v1/bots/{draft_handle}/publishes").json()["data"]}
    result = j.call("POST", "/upgrade", body={"publish_id": v1["publication_id"]})
    assert result
    v2 = next(card for card in j.cards() if card["version"] == v1["version"] + 1)
    e2e_recorder.expect("successor draft", (v2["status"], v2["live_version"]), ("draft", v1["version"]))
    handle = j.binding("draft")["device_id"]

    def upgraded():
        response = j.baas.get(f"/api/v1/bots/{handle}/publishes")
        assert response.status_code == 200
        workflows = [row for row in response.json()["data"] if row["id"] not in prior_workflows]
        return bool(workflows) and all(row["status"] == "SUCCESS" for row in workflows), [row["status"] for row in workflows]

    j.wait(upgraded, "upgraded draft workflow")
    j.release(v2)
    j.healthy(1)
    allowed = j.call("GET", f"/{v2['publication_id']}/can-rollback")
    e2e_recorder.expect("rollback target", (allowed["can_rollback"], allowed["target_publish_id"]), (True, v1["publication_id"]))
    result = j.call("POST", f"/{v2['publication_id']}/rollback")
    e2e_recorder.expect("rollback destination", result["target_publish_id"], v1["publication_id"])
    restored = j.wait_card(v1, "running")
    demoted = j.wait_card(v2, "draft")
    e2e_recorder.expect("restored live version", (restored["live_version"], demoted["live_version"]), (v1["version"], v1["version"]))
    progress = j.api("GET", f"{j.lifecycle}/{v1['publication_id']}/progress")
    assert progress["publish_id"] != prior and progress["status"] == "SUCCESS"
    j.healthy(1)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-013", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/{publish_id}/restart",
            "POST /api/service-bot/publish/{publish_id}/restart-in-place",
            "POST /api/service-bot/publish/{publish_id}/restart_status"],
    summary="Legacy restart and in-place restart settle sequentially and preserve the live publication",
)
def test_legacy_restart(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    live = j.release(j.create())
    before = j.healthy(1)
    for action in ("restart", "restart-in-place"):
        result = j.call("POST", f"/{live['publication_id']}/{action}")
        assert result["success"] is True

        def settled():
            progress = j.call("POST", f"/{live['publication_id']}/restart_status")
            return (progress.get("data") or {}).get("status") == "SUCCESS", progress

        progress = j.wait(settled, action + " completed")
        assert progress["data"]["status"] == "SUCCESS"
        after = j.healthy(1)
        e2e_recorder.expect("same device identity", [row["id"] for row in after], [row["id"] for row in before])
        if action == "restart-in-place":
            e2e_recorder.expect("in-place provider identity", [row["provider_instance_id"] for row in after], [row["provider_instance_id"] for row in before])
        card = j.wait_card(live, "running")
        e2e_recorder.expect("restart live version", card["live_version"], live["version"])
        before = after


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-014", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/{publish_id}/retry",
            "POST /api/service-bot/publish/{publish_id}/status",
            "GET /api/service-bot/publish/{publish_id}/can-restore-draft",
            "POST /api/service-bot/publish/{publish_id}/restore-draft",
            "GET /api/service-bot/publish/{publish_id}/draft-restore-operations/{operation_id}"],
    summary="Fresh draft rejects retry, missing restore artifacts and stale optimistic status writes",
)
def test_draft_recovery_guards(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    draft = j.create()
    suffix = f"/{draft['publication_id']}"
    for action in ("retry", "restore-draft"):
        _, result = j.legacy("POST", P + suffix + "/" + action)
        rejected(result, 400)
    allowed = j.call("GET", suffix + "/can-restore-draft")
    e2e_recorder.expect("no restore artifact", (allowed["can_restore_draft"], allowed["restore_source"]), (False, None))
    assert "首次" in allowed["reason"]
    _, absent = j.legacy("GET", P + suffix + f"/draft-restore-operations/{MISSING}")
    rejected(absent, 404)
    _, stale = j.legacy("POST", P + suffix + "/status", body={
        "target_status": "draft", "source_status": "building", "failed_status": "failed"})
    rejected(stale, 404)
    record = j.record(draft)
    e2e_recorder.expect("draft unchanged", (record["status"], record["version"]), ("draft", draft["version"]))


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-015", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/upgrade_bot_type",
            "POST /api/service-bot/publish/update_bot_type",
            "POST /api/service-bot/publish/create_first_publish"],
    summary="Personal Bot conversion produces one service draft and rejects duplicate first publication",
)
def test_bot_conversion(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    status, response = j.sim.request("POST", "/openapi/v1/bots",
        query={"user_id": j.sim.staff_id}, body={"bot_name": j.name, "bot_desc": "Legacy conversion",
        "engine": "openclaw", "bot_type": "personal", "cluster_name": "ACRA"})
    bot_id = (response.get("data") or {}).get("bot_id")
    if bot_id:
        j.bot = "/openapi/v1/bots/" + bot_id
    e2e_recorder.expect("personal Bot created", status, 201)
    j.binding("draft")
    j.wait_ready()
    e2e_recorder.expect("personal type before conversion", j.api("GET", j.bot)["bot_type"], "personal")
    converted = j.call("POST", "/upgrade_bot_type", body={"bot_id": bot_id})
    assert converted
    card = j.cards()[0]
    j.binding("draft")
    e2e_recorder.expect("converted draft", (card["status"], card["version"]), ("draft", 1))
    detail = j.api("GET", j.bot)
    e2e_recorder.expect("converted type", detail["bot_type"], "service")
    _, duplicate = j.legacy("POST", P + "/create_first_publish", body={"bot_id": bot_id, "name": j.name})
    rejected(duplicate, 409)
    updated = j.call("POST", "/update_bot_type", body={"bot_id": bot_id, "bot_type": "service"})
    assert updated
    e2e_recorder.expect("type reread", j.api("GET", j.bot)["bot_type"], "service")
    e2e_recorder.expect("single publication", len(j.cards()), 1)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-016", layer="simulator",
    suite="backend-legacy-publication", state="ready",
    covers=["POST /api/service-bot/publish/{publish_id}/offline",
            "POST /api/service-bot/publish/{publish_id}/delete"],
    summary="Live deletion is refused; legacy offline releases runtime before draft deletion and 404 readback",
)
def test_legacy_offline_delete(http_publication, resource_registry, e2e_recorder):
    j = http_publication
    live = j.release(j.create())
    j.healthy(1)
    _, denied = j.legacy("POST", f"{P}/{live['publication_id']}/delete")
    rejected(denied, 400)
    result = j.call("POST", f"/{live['publication_id']}/offline")
    assert result
    offline = j.wait_card(live, "offline")
    e2e_recorder.expect("offline has no live version", offline["live_version"], None)
    record = j.record(live)
    e2e_recorder.expect("released publication", record["status"], "released")
    e2e_recorder.expect("no online instances", j.api("GET", j.bot + "/containers", allow_unpublished="true")["instances"], [])
    draft = next(card for card in j.cards() if card["status"] == "draft")
    result = j.call("POST", f"/{draft['publication_id']}/delete")
    e2e_recorder.expect("deleted Bot", result["deleted"], True)
    status, _ = j.sim.get_bot(j.bot_id)
    e2e_recorder.expect("deleted Bot readback", status, 404)
    j.api("GET", j.lifecycle, 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-017", layer="service-api",
    suite="backend-legacy-publication", state="ready",
    covers=["GET /api/service-bot/publish/ops/publish-symlinks"],
    summary="Symlink preflight rejects invalid stages and versions and never reports a missing Bot as clean",
)
def test_missing_symlink_preflight(legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    path = P + "/ops/publish-symlinks"
    query = {"bot_id": "missing", "entity_id": owner, "stage": "verify", "version": 1}
    for field, value in (("stage", "draft"), ("version", 0)):
        _, invalid = call("GET", path, 422, query={**query, field: value})
        validation(invalid, field)
    for stage in ("verify", "online"):
        _, result = call("GET", path, query={**query, "stage": stage})
        rejected(result, 409)
        e2e_recorder.expect(f"{stage} preflight failure", result["message"], "bot_not_found")
