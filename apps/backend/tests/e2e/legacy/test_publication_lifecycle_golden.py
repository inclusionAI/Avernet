"""Golden Simulator E2E for Legacy (/api/*) service-Bot release, capacity, rollback and exit.

Closes P0 capability matrix gaps R3C4 (business effect) and R3C5 (recovery/exit)
for Legacy publication routes by pairing Legacy /api/service-bot/publish/* actions
with cross-service BaaS device-identity readbacks and full LIFO cleanup.
"""

import httpx

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.publication_support import http_publication as http_publication

P = "/api/service-bot/publish"
BAAS_BOTS = "/api/v1/bots"


def _rejected(payload, code):
    assert payload["success"] is False
    assert payload["error_code"] == code
    assert payload["data"] is None


def _baas_get(j, route, **kwargs):
    def probe():
        try:
            response = j.baas.get(route, **kwargs)
        except httpx.TransportError as error:
            return False, type(error).__name__
        if response.status_code in (502, 503, 504):
            return False, response.status_code
        return True, response

    return j.sim.wait_until(probe, timeout=100, interval=3, desc="BaaS readback")


def _verify_online_runtime(j, publication, count, recorder):
    """Cross-verify Backend online instances against BaaS ACTIVE device identities."""
    instances = j.healthy(count)
    recorder.expect(
        "online instance health",
        [row["status"] for row in instances],
        ["healthy"] * count,
    )
    provider_ids = {
        row["provider_instance_id"]
        for row in instances
        if row.get("provider_instance_id")
    }
    recorder.expect("distinct online provider instances", len(provider_ids), count)

    binding = j.binding("online")
    recorder.expect(
        "online binding targets live publication",
        (binding["publish_id"], binding["device_provider"]),
        (publication["publication_id"], "baas"),
    )
    handle = binding["device_id"]
    response = _baas_get(j, f"{BAAS_BOTS}/{handle}/devices")
    assert response.status_code == 200, (
        f"online BaaS devices: HTTP {response.status_code}"
    )
    active_uuids = {
        row["device_uuid"]
        for batch in response.json()["data"]
        for row in batch["items"]
        if row["status"] == "ACTIVE"
    }
    recorder.expect(
        "Backend and BaaS online device identities match",
        sorted(active_uuids),
        sorted(row["id"] for row in instances),
    )
    return instances, binding


def _online_baas_devices_stopped(j, handle):
    response = _baas_get(j, f"{BAAS_BOTS}/{handle}/devices")
    if response.status_code == 404:
        return True, "absent"
    assert response.status_code == 200, (
        f"offline BaaS devices: HTTP {response.status_code}"
    )
    active = sum(
        row["status"] not in {"FAILED", "RELEASED", "STOPPED"}
        for batch in response.json()["data"]
        for row in batch["items"]
    )
    return active == 0, active


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-LIFECYCLE-001",
    layer="simulator",
    suite="backend-legacy-publication-golden",
    state="ready",
    covers=[
        "POST /api/service-bot/publish/process",
        "POST /api/service-bot/publish/{publish_id}/sync",
        "GET /api/service-bot/publish/{publish_id}",
        "GET /api/service-bot/publish/{publish_id}/engine-config",
        "GET /api/service-bot/publish/{bot_id}/binding",
        "POST /api/service-bot/publish/update-service-bot-config",
        "POST /api/service-bot/publish/{publish_id}/scale",
        "POST /api/service-bot/publish/{publish_id}/scale/status",
        "POST /api/service-bot/publish/{publish_id}/offline",
        "POST /api/service-bot/publish/{publish_id}/delete",
    ],
    summary=(
        "Legacy release and scale-to-2 match BaaS ACTIVE device identities, "
        "then legacy offline and delete clear online bindings, BaaS devices and Backend records"
    ),
)
def test_legacy_publish_scale_and_offline_exit(
    http_publication, resource_registry, e2e_recorder
):
    j = http_publication
    draft = j.create()

    # R3C4: Advance draft through verify to online via Legacy /process + /sync.
    verifying = j.advance(draft, "validating")
    verify_binding = j.binding("verify")
    e2e_recorder.expect(
        "verify stage projection",
        (verifying["version"], verify_binding["publish_id"]),
        (draft["version"], draft["publication_id"]),
    )

    online_record = j.advance(draft, "success")
    live = j.wait_card(draft, "running")
    e2e_recorder.expect(
        "online publication version",
        (online_record["status"], online_record["version"], live["live_version"]),
        ("success", draft["version"], draft["version"]),
    )
    engine_config = j.call("GET", f"/{live['publication_id']}/engine-config")
    e2e_recorder.expect(
        "live engine config readable", isinstance(engine_config, dict), True
    )
    _, online_binding = _verify_online_runtime(j, live, 1, e2e_recorder)
    online_handle = online_binding["device_id"]

    # R3C4: Scale online capacity to 2 replicas via Legacy routes and cross-check BaaS.
    config = j.call(
        "POST",
        "/update-service-bot-config",
        body={
            "bot_id": j.bot_id,
            "owner_id": j.sim.staff_id,
            "config_update": {"device_count": 2},
        },
    )
    e2e_recorder.expect(
        "desired replica count updated",
        config["service_bot_config"]["device_count"],
        2,
    )
    scaled = j.call("POST", f"/{live['publication_id']}/scale")
    e2e_recorder.expect(
        "scale targets live online handle",
        (scaled["publish_id"], scaled["target_count"], scaled["bot_uuid"]),
        (live["publication_id"], 2, online_handle),
    )
    scale_progress = j.workflow(scaled["baas_publish_id"])
    e2e_recorder.expect(
        "scale workflow shortfall", scale_progress["replica_shortfall"], 0
    )
    scale_status = j.call("POST", f"/{live['publication_id']}/scale/status")
    e2e_recorder.expect(
        "scale status publication", scale_status["publish_id"], live["publication_id"]
    )
    _verify_online_runtime(j, live, 2, e2e_recorder)

    # R3C5: Live deletion must be refused before offline.
    _, denied = j.legacy("POST", f"{P}/{live['publication_id']}/delete")
    _rejected(denied, 400)

    # R3C5: Legacy offline releases online runtime and clears online binding and BaaS devices.
    offline_ack = j.call("POST", f"/{live['publication_id']}/offline")
    assert offline_ack
    offline_card = j.wait_card(live, "offline")
    released = j.record(live)
    e2e_recorder.expect(
        "offline publication settled",
        (offline_card["live_version"], released["status"]),
        (None, "released"),
    )
    _, missing_online = j.legacy(
        "GET",
        f"{P}/{j.bot_id}/binding",
        query={"owner_id": j.sim.staff_id, "stage": "online"},
    )
    _rejected(missing_online, 404)
    e2e_recorder.expect(
        "no online instances after offline",
        j.api("GET", j.bot + "/containers", allow_unpublished="true")["instances"],
        [],
    )
    j.wait(
        lambda: _online_baas_devices_stopped(j, online_handle),
        "online BaaS devices stopped after legacy offline",
    )

    # R3C5: Delete remaining draft via Legacy delete and verify 404 readbacks.
    remaining_draft = next(card for card in j.cards() if card["status"] == "draft")
    deleted = j.call("POST", f"/{remaining_draft['publication_id']}/delete")
    e2e_recorder.expect("legacy draft deleted", deleted["deleted"], True)
    bot_status, _ = j.sim.get_bot(j.bot_id)
    e2e_recorder.expect("deleted Bot 404 readback", bot_status, 404)
    j.api("GET", j.lifecycle, 404)
    _, missing_draft = j.legacy(
        "GET",
        f"{P}/{j.bot_id}/binding",
        query={"owner_id": j.sim.staff_id, "stage": "draft"},
    )
    _rejected(missing_draft, 404)


@e2e_case(
    id="BACKEND-LEGACY-PUBLISH-LIFECYCLE-002",
    layer="simulator",
    suite="backend-legacy-publication-golden",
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
    summary=(
        "Legacy upgrade publishes v2 and legacy rollback restores v1 with a new BaaS workflow, "
        "restored online binding, chained-rollback guard and BaaS device-identity parity"
    ),
)
def test_legacy_upgrade_and_rollback_recovery(
    http_publication, resource_registry, e2e_recorder
):
    j = http_publication
    v1 = j.release(j.create())
    _verify_online_runtime(j, v1, 1, e2e_recorder)
    prior_workflow = j.api("GET", f"{j.lifecycle}/{v1['publication_id']}/progress")[
        "publish_id"
    ]

    # Upgrade v1 to successor draft v2 via Legacy /upgrade.
    draft_handle = j.binding("draft")["device_id"]
    prior_draft_workflows = {
        row["id"]
        for row in _baas_get(j, f"{BAAS_BOTS}/{draft_handle}/publishes").json()["data"]
    }
    upgraded = j.call("POST", "/upgrade", body={"publish_id": v1["publication_id"]})
    assert upgraded
    v2 = next(card for card in j.cards() if card["version"] == v1["version"] + 1)
    e2e_recorder.expect(
        "successor draft preserves live v1",
        (v2["status"], v2["version"], v2["live_version"]),
        ("draft", v1["version"] + 1, v1["version"]),
    )
    new_draft_handle = j.binding("draft")["device_id"]

    def draft_upgrade_settled():
        response = _baas_get(j, f"{BAAS_BOTS}/{new_draft_handle}/publishes")
        assert response.status_code == 200
        created = [
            row
            for row in response.json()["data"]
            if row["id"] not in prior_draft_workflows
        ]
        if not created:
            return False, "upgrade workflow absent"
        statuses = [row["status"] for row in created]
        assert not any(
            state in {"FAILED", "REJECTED", "REVOKED"} for state in statuses
        ), f"draft upgrade workflow failed: {statuses}"
        return all(state == "SUCCESS" for state in statuses), statuses

    j.wait(draft_upgrade_settled, "upgraded draft BaaS workflow completion")

    # Release v2 via Legacy /process + /sync and verify cross-service BaaS parity.
    live_v2 = j.release(v2)
    e2e_recorder.expect(
        "v2 live version",
        (live_v2["version"], live_v2["live_version"]),
        (v2["version"], v2["version"]),
    )
    _verify_online_runtime(j, live_v2, 1, e2e_recorder)

    # R3C5: Verify rollback eligibility and execute Legacy rollback from v2 to v1.
    allowed = j.call("GET", f"/{v2['publication_id']}/can-rollback")
    e2e_recorder.expect(
        "rollback eligible to v1",
        (
            allowed["can_rollback"],
            allowed["target_publish_id"],
            allowed["target_version"],
        ),
        (True, v1["publication_id"], v1["version"]),
    )
    rollback = j.call("POST", f"/{v2['publication_id']}/rollback")
    e2e_recorder.expect(
        "rollback acknowledges source and target",
        (
            rollback["rolled_back_publish_id"],
            rollback["target_publish_id"],
            rollback["target_version"],
        ),
        (v2["publication_id"], v1["publication_id"], v1["version"]),
    )

    restored = j.wait_card(v1, "running")
    demoted = j.wait_card(v2, "draft")
    e2e_recorder.expect(
        "cards reflect restored v1",
        (restored["live_version"], demoted["live_version"]),
        (v1["version"], v1["version"]),
    )
    e2e_recorder.expect(
        "legacy publication records flipped cleanly",
        (j.record(v1)["status"], j.record(v2)["status"]),
        ("success", "draft"),
    )
    guard = j.call("GET", f"/{v1['publication_id']}/can-rollback")
    e2e_recorder.expect(
        "restored version blocks chained rollback",
        guard["can_rollback"],
        False,
    )

    rollback_progress = j.api("GET", f"{j.lifecycle}/{v1['publication_id']}/progress")
    e2e_recorder.expect(
        "rollback settled via new BaaS workflow",
        (
            rollback_progress["publish_id"] != prior_workflow,
            rollback_progress["status"],
            rollback_progress["replica_shortfall"],
        ),
        (True, "SUCCESS", 0),
    )
    # Cross-service readback: restored v1 online binding & BaaS ACTIVE device match.
    _verify_online_runtime(j, restored, 1, e2e_recorder)
