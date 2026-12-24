"""Legacy service-Bot publication admission, acceptance and BaaS delivery golden journeys."""

import httpx
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.publication_support import http_publication as http_publication

B = "/api/bots"
P = "/api/service-bot/publish"


def _rejected(payload, code):
    assert payload["success"] is False
    assert payload["error_code"] == code
    assert payload["data"] is None


def _baas_get(j, path, **kwargs):
    def probe():
        try:
            response = j.baas.get(path, **kwargs)
        except httpx.TransportError as error:
            return False, type(error).__name__
        if response.status_code in (502, 503, 504):
            return False, response.status_code
        return True, response

    return j.sim.wait_until(probe, timeout=100, interval=3, desc=f"BaaS GET {path}")


def _wait_baas_stage_active(j, handle, desc):
    """Cross-service readback from BaaS proving bot, workflow and devices are active."""

    def probe():
        detail = _baas_get(j, f"/api/v1/bots/{handle}")
        assert detail.status_code == 200, f"BaaS bot detail HTTP {detail.status_code}"
        bot_status = detail.json()["data"]["status"]
        assert bot_status != "FAILED", f"BaaS bot {handle} failed"

        publishes = _baas_get(j, f"/api/v1/bots/{handle}/publishes")
        assert publishes.status_code == 200, (
            f"BaaS publishes HTTP {publishes.status_code}"
        )
        workflows = publishes.json()["data"]
        if not workflows:
            return False, "no BaaS workflow"
        latest_id = max(workflows, key=lambda row: row["id"])["id"]

        progress_resp = _baas_get(j, f"/api/v1/publishes/{latest_id}/progress")
        assert progress_resp.status_code == 200, (
            f"BaaS workflow progress HTTP {progress_resp.status_code}"
        )
        progress = progress_resp.json()["data"]
        wf_status = progress["status"]
        assert wf_status not in {"FAILED", "REJECTED", "REVOKED"}, (
            f"BaaS workflow {latest_id} {wf_status}"
        )

        devices_resp = _baas_get(j, f"/api/v1/bots/{handle}/devices")
        assert devices_resp.status_code == 200, (
            f"BaaS devices HTTP {devices_resp.status_code}"
        )
        active_devices = sorted(
            row["device_uuid"]
            for batch in devices_resp.json()["data"]
            for row in batch["items"]
            if row["status"] == "ACTIVE"
        )
        ready = (
            bot_status == "ACTIVE" and wf_status == "SUCCESS" and bool(active_devices)
        )
        snapshot = {
            "bot_status": bot_status,
            "workflow_id": latest_id,
            "workflow_status": wf_status,
            "replica_shortfall": progress.get("replica_shortfall", 0),
            "active_devices": active_devices,
        }
        return ready, snapshot

    return j.wait(probe, desc)


def _wait_baas_devices_stopped(j, handle):
    def probe():
        response = _baas_get(j, f"/api/v1/bots/{handle}/devices")
        if response.status_code == 404:
            return True, "absent"
        assert response.status_code == 200, (
            f"BaaS offline devices HTTP {response.status_code}"
        )
        active = sum(
            row["status"] not in {"FAILED", "RELEASED", "STOPPED"}
            for batch in response.json()["data"]
            for row in batch["items"]
        )
        return active == 0, active

    return j.wait(probe, "BaaS online devices stopped")


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-DELIVERY-001",
    layer="simulator",
    suite="backend-legacy-publication",
    state="ready",
    covers=[
        "GET /api/bots/{bot_id}",
        "GET /api/bots/{bot_id}/status",
        "POST /api/service-bot/publish/create_first_publish",
        "POST /api/service-bot/publish/update-service-bot-config",
        "POST /api/service-bot/publish/process",
        "POST /api/service-bot/publish/{publish_id}/sync",
        "GET /api/service-bot/publish/{publish_id}",
        "GET /api/service-bot/publish/{publish_id}/engine-config",
        "GET /api/service-bot/publish/{bot_id}/binding",
        "POST /api/service-bot/publish/{publish_id}/check_approval",
        "POST /api/service-bot/publish/{publish_id}/status",
        "POST /api/service-bot/publish/{publish_id}/retry",
        "GET /api/service-bot/publish/{publish_id}/can-restore-draft",
        "POST /api/service-bot/publish/{publish_id}/restore-draft",
        "GET /api/service-bot/publish/{publish_id}/can-rollback",
        "POST /api/service-bot/publish/{publish_id}/offline",
        "POST /api/service-bot/publish/{publish_id}/delete",
    ],
    summary="Legacy publish guards, draft acceptance and verify/online delivery penetrate BaaS with cross-service readback and 404 teardown",
)
def test_legacy_publish_admission_acceptance_and_baas_delivery(
    http_publication, resource_registry, e2e_recorder
):
    j = http_publication
    draft = j.create()
    pub_id = draft["publication_id"]
    owner_query = {"owner_id": j.sim.staff_id}

    # --- R3C2: Draft acceptance & persistence via Legacy /api/* ---
    draft_record = j.record(draft)
    e2e_recorder.expect(
        "R3C2 persisted draft publication record",
        (
            draft_record["id"],
            draft_record["source_bot_id"],
            draft_record["owner_id"],
            draft_record["status"],
            draft_record["version"],
        ),
        (pub_id, j.bot_id, j.sim.staff_id, "draft", draft["version"]),
    )

    _, status_env = j.legacy("GET", f"{B}/{j.bot_id}/status", query=owner_query)
    assert status_env["success"] is True
    e2e_recorder.expect(
        "R3C2 legacy draft runtime ready",
        (status_env["data"]["is_ready"], status_env["data"]["binding_status"]),
        (True, "ACTIVE"),
    )

    cfg = j.call(
        "POST",
        "/update-service-bot-config",
        body={
            "bot_id": j.bot_id,
            "owner_id": j.sim.staff_id,
            "config_update": {"device_count": 1, "should_approval": False},
        },
    )
    e2e_recorder.expect(
        "R3C2 service bot config persisted",
        (
            cfg["service_bot_config"]["device_count"],
            cfg["service_bot_config"]["should_approval"],
        ),
        (1, False),
    )
    _, bot_env = j.legacy("GET", f"{B}/{j.bot_id}", query=owner_query)
    assert bot_env["success"] is True
    persisted_cfg = (bot_env["data"].get("ext") or {}).get("service_bot_config") or {}
    e2e_recorder.expect(
        "R3C2 bot ext readback matches service config",
        (persisted_cfg.get("device_count"), persisted_cfg.get("should_approval")),
        (1, False),
    )

    draft_binding = j.binding("draft")
    draft_handle = draft_binding["device_id"]
    e2e_recorder.expect(
        "R3C2 draft binding has no publish_id", draft_binding["publish_id"], None
    )
    draft_baas = _wait_baas_stage_active(j, draft_handle, "BaaS draft runtime active")
    e2e_recorder.expect(
        "R3C2 BaaS draft workflow and bot active",
        (
            draft_baas["bot_status"],
            draft_baas["workflow_status"],
            bool(draft_baas["active_devices"]),
        ),
        ("ACTIVE", "SUCCESS", True),
    )

    # --- R3C1: Admission guards on fresh draft ---
    for action in ("online", "offline"):
        _, denied = j.legacy(
            "POST", f"{P}/{pub_id}/check_approval", body={"action": action}
        )
        _rejected(denied, 400)
        assert "draft" in denied["message"]
    for action in ("retry", "restore-draft"):
        _, denied = j.legacy("POST", f"{P}/{pub_id}/{action}")
        _rejected(denied, 400)
    restore_check = j.call("GET", f"/{pub_id}/can-restore-draft")
    e2e_recorder.expect(
        "R3C1 fresh draft cannot restore",
        (restore_check["can_restore_draft"], restore_check["restore_source"]),
        (False, None),
    )
    _, stale = j.legacy(
        "POST",
        f"{P}/{pub_id}/status",
        body={
            "target_status": "draft",
            "source_status": "building",
            "failed_status": "failed",
        },
    )
    _rejected(stale, 404)
    _, dup_first = j.legacy(
        "POST",
        f"{P}/create_first_publish",
        body={"bot_id": j.bot_id, "name": j.name},
    )
    _rejected(dup_first, 409)
    for stage in ("verify", "online"):
        _, absent = j.legacy(
            "GET",
            f"{P}/{j.bot_id}/binding",
            query={"owner_id": j.sim.staff_id, "stage": stage},
        )
        _rejected(absent, 404)
    unchanged = j.record(draft)
    e2e_recorder.expect(
        "R3C1 guards left draft intact",
        (unchanged["status"], unchanged["version"]),
        ("draft", draft["version"]),
    )

    # --- R3C3: Verify stage delivery + cross-service BaaS readback ---
    verifying = j.advance(draft, "validating")
    e2e_recorder.expect(
        "R3C3 verify record persisted",
        (verifying["status"], verifying["version"]),
        ("validating", draft["version"]),
    )
    _, premature_offline = j.legacy(
        "POST", f"{P}/{pub_id}/check_approval", body={"action": "offline"}
    )
    _rejected(premature_offline, 400)

    verify_binding = j.binding("verify")
    verify_handle = verify_binding["device_id"]
    e2e_recorder.expect(
        "R3C3 verify binding matches publication",
        (
            verify_binding["publish_id"],
            verify_binding["publish_status"],
            verify_handle != draft_handle,
        ),
        (pub_id, "validating", True),
    )
    verify_baas = _wait_baas_stage_active(
        j, verify_handle, "BaaS verify runtime active"
    )
    e2e_recorder.expect(
        "R3C3 BaaS verify workflow and devices active",
        (
            verify_baas["bot_status"],
            verify_baas["workflow_status"],
            verify_baas["replica_shortfall"],
            bool(verify_baas["active_devices"]),
        ),
        ("ACTIVE", "SUCCESS", 0, True),
    )
    verify_engine_cfg = j.call("GET", f"/{pub_id}/engine-config")
    e2e_recorder.expect(
        "R3C3 verify engine-config readable from deployed device",
        isinstance(verify_engine_cfg, dict),
        True,
    )

    # --- R3C3: Online stage delivery + cross-service BaaS readback ---
    online = j.advance(draft, "success")
    e2e_recorder.expect(
        "R3C3 online record persisted",
        (online["status"], online["version"]),
        ("success", draft["version"]),
    )
    online_binding = j.binding("online")
    online_handle = online_binding["device_id"]
    e2e_recorder.expect(
        "R3C3 online binding distinct from draft and verify",
        (
            online_binding["publish_id"],
            online_binding["publish_status"],
            online_handle not in {draft_handle, verify_handle},
        ),
        (pub_id, "success", True),
    )
    online_baas = _wait_baas_stage_active(
        j, online_handle, "BaaS online runtime active"
    )
    e2e_recorder.expect(
        "R3C3 BaaS online workflow distinct and settled",
        (
            online_baas["bot_status"],
            online_baas["workflow_status"],
            online_baas["replica_shortfall"],
            online_baas["workflow_id"] != verify_baas["workflow_id"],
        ),
        ("ACTIVE", "SUCCESS", 0, True),
    )
    instances = j.healthy(1)
    e2e_recorder.expect(
        "R3C3 Backend and BaaS online device identities match",
        online_baas["active_devices"],
        sorted(row["id"] for row in instances),
    )
    online_engine_cfg = j.call("GET", f"/{pub_id}/engine-config")
    e2e_recorder.expect(
        "R3C3 online engine-config readable from deployed device",
        isinstance(online_engine_cfg, dict),
        True,
    )

    # --- R3C1 live guards + Legacy offline + BaaS stopped-device readback + delete 404 ---
    _, delete_live_denied = j.legacy("POST", f"{P}/{pub_id}/delete")
    _rejected(delete_live_denied, 400)
    first_rollback = j.call("GET", f"/{pub_id}/can-rollback")
    e2e_recorder.expect(
        "R3C1 first live version cannot rollback", first_rollback["can_rollback"], False
    )

    assert j.call("POST", f"/{pub_id}/offline")
    offline_card = j.wait_card(draft, "offline")
    e2e_recorder.expect(
        "R3C3 offline clears live version", offline_card["live_version"], None
    )
    e2e_recorder.expect(
        "R3C3 offline publication released", j.record(draft)["status"], "released"
    )
    e2e_recorder.expect(
        "R3C3 no online instances after offline",
        j.api("GET", j.bot + "/containers", allow_unpublished="true")["instances"],
        [],
    )
    _, online_absent = j.legacy(
        "GET",
        f"{P}/{j.bot_id}/binding",
        query={"owner_id": j.sim.staff_id, "stage": "online"},
    )
    _rejected(online_absent, 404)
    _wait_baas_devices_stopped(j, online_handle)

    remaining_draft = next(card for card in j.cards() if card["status"] == "draft")
    deleted = j.call("POST", f"/{remaining_draft['publication_id']}/delete")
    e2e_recorder.expect("R3C3 legacy draft delete succeeded", deleted["deleted"], True)
    bot_status, _ = j.sim.get_bot(j.bot_id)
    e2e_recorder.expect("R3C3 deleted Bot OpenAPI readback 404", bot_status, 404)
    _, legacy_bot_after = j.legacy("GET", f"{B}/{j.bot_id}", query=owner_query)
    _rejected(legacy_bot_after, 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-DELIVERY-002",
    layer="simulator",
    suite="backend-legacy-publication",
    state="ready",
    covers=[
        "POST /api/service-bot/publish/process",
        "POST /api/service-bot/publish/{publish_id}/sync",
        "GET /api/service-bot/publish/{publish_id}",
        "GET /api/service-bot/publish/{bot_id}/binding",
        "POST /api/service-bot/publish/upgrade",
        "GET /api/service-bot/publish/{publish_id}/can-rollback",
        "POST /api/service-bot/publish/{publish_id}/rollback",
    ],
    summary="Legacy upgrade and rollback penetrate BaaS workflows and restore v1 active devices with cross-layer 404 teardown",
)
def test_legacy_upgrade_and_rollback_baas_delivery(
    http_publication, resource_registry, e2e_recorder
):
    j = http_publication
    v1_draft = j.create()

    # R3C1 guard: cannot upgrade a draft that has not succeeded yet.
    _, upgrade_draft_denied = j.legacy(
        "POST", f"{P}/upgrade", body={"publish_id": v1_draft["publication_id"]}
    )
    _rejected(upgrade_draft_denied, 400)

    v1 = j.release(v1_draft)
    v1_instances = j.healthy(1)
    v1_online_binding = j.binding("online")
    v1_online_baas = _wait_baas_stage_active(
        j, v1_online_binding["device_id"], "BaaS v1 online runtime active"
    )
    e2e_recorder.expect(
        "R3C3 v1 Backend and BaaS online devices match",
        v1_online_baas["active_devices"],
        sorted(row["id"] for row in v1_instances),
    )

    draft_handle = j.binding("draft")["device_id"]
    prior_draft_wf_ids = {
        row["id"]
        for row in _baas_get(j, f"/api/v1/bots/{draft_handle}/publishes").json()["data"]
    }

    # R3C2 + R3C3: Legacy upgrade creates v2 draft and runs a new BaaS draft workflow.
    upgraded_record = j.call(
        "POST", "/upgrade", body={"publish_id": v1["publication_id"]}
    )
    assert upgraded_record
    v2_card = next(card for card in j.cards() if card["version"] == v1["version"] + 1)
    v2_record = j.record(v2_card)
    e2e_recorder.expect(
        "R3C2 upgraded v2 draft persisted",
        (v2_record["status"], v2_record["version"], v2_record["last_pub_id"]),
        ("draft", v1["version"] + 1, v1["publication_id"]),
    )

    new_draft_handle = j.binding("draft")["device_id"]

    def draft_upgrade_settled():
        resp = _baas_get(j, f"/api/v1/bots/{new_draft_handle}/publishes")
        assert resp.status_code == 200
        created = [
            row for row in resp.json()["data"] if row["id"] not in prior_draft_wf_ids
        ]
        if not created:
            return False, "upgrade workflow absent"
        statuses = [row["status"] for row in created]
        assert not (set(statuses) & {"FAILED", "REJECTED", "REVOKED"}), (
            f"upgrade draft workflow failed: {statuses}"
        )
        return all(status == "SUCCESS" for status in statuses), statuses

    j.wait(draft_upgrade_settled, "BaaS upgraded draft workflow settled")

    # R3C3: Deliver v2 to online and verify BaaS workflow & devices.
    v2_live = j.release(v2_card)
    v2_instances = j.healthy(1)
    v2_online_binding = j.binding("online")
    e2e_recorder.expect(
        "R3C3 v2 online binding matches v2 publication",
        (v2_online_binding["publish_id"], v2_online_binding["publish_status"]),
        (v2_live["publication_id"], "success"),
    )
    v2_online_baas = _wait_baas_stage_active(
        j, v2_online_binding["device_id"], "BaaS v2 online runtime active"
    )
    e2e_recorder.expect(
        "R3C3 v2 BaaS online devices match Backend",
        (
            v2_online_baas["workflow_status"],
            v2_online_baas["replica_shortfall"],
            v2_online_baas["active_devices"],
        ),
        ("SUCCESS", 0, sorted(row["id"] for row in v2_instances)),
    )

    # R3C1 + R3C3: Rollback v2 -> v1 through Legacy and cross-check BaaS restoration.
    can_rb = j.call("GET", f"/{v2_live['publication_id']}/can-rollback")
    e2e_recorder.expect(
        "R3C1 rollback target points to v1",
        (can_rb["can_rollback"], can_rb["target_publish_id"], can_rb["target_version"]),
        (True, v1["publication_id"], v1["version"]),
    )
    rb = j.call("POST", f"/{v2_live['publication_id']}/rollback")
    e2e_recorder.expect(
        "R3C2 rollback accepted for v1",
        (rb["rolled_back_publish_id"], rb["target_publish_id"]),
        (v2_live["publication_id"], v1["publication_id"]),
    )
    restored = j.wait_card(v1, "running")
    demoted = j.wait_card(v2_live, "draft")
    e2e_recorder.expect(
        "R3C3 v1 restored live and v2 demoted to draft",
        (
            restored["live_version"],
            demoted["live_version"],
            j.record(v1)["status"],
            j.record(v2_live)["status"],
        ),
        (v1["version"], v1["version"], "success", "draft"),
    )
    cannot_rb = j.call("GET", f"/{v1['publication_id']}/can-rollback")
    e2e_recorder.expect(
        "R3C1 restored v1 cannot roll back further", cannot_rb["can_rollback"], False
    )

    restored_binding = j.binding("online")
    e2e_recorder.expect(
        "R3C3 restored online binding points back to v1",
        (restored_binding["publish_id"], restored_binding["publish_status"]),
        (v1["publication_id"], "success"),
    )
    restored_baas = _wait_baas_stage_active(
        j, restored_binding["device_id"], "BaaS restored v1 online runtime active"
    )
    restored_instances = j.healthy(1)
    e2e_recorder.expect(
        "R3C3 BaaS rollback workflow distinct and restored devices active",
        (
            restored_baas["bot_status"],
            restored_baas["workflow_status"],
            restored_baas["replica_shortfall"],
            restored_baas["workflow_id"] != v1_online_baas["workflow_id"],
            restored_baas["active_devices"],
        ),
        ("ACTIVE", "SUCCESS", 0, True, sorted(row["id"] for row in restored_instances)),
    )
