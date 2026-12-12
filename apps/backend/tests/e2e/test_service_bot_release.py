"""End-to-end coverage of the service-Bot release lifecycle."""

from avernet_e2e.marker import e2e_case
from tests.e2e.service_bot_release_support import release_journey as release_journey


@e2e_case(
    id="BACKEND-PUBLISH-005",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "PUT /openapi/v1/bots/{bot_id}/lifecycle/approval",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/offline",
        "DELETE /openapi/v1/bots/{bot_id}/lifecycle",
    ],
    summary="Publish a service Bot directly as owner with approval enabled, then take it offline and delete it",
)
def test_owner_direct_release(release_journey, resource_registry):
    journey = release_journey.register_resources(resource_registry)
    draft = journey.create()
    policy = journey.api(
        "PUT", journey.lifecycle + "/approval", body={"should_approval": True}
    )
    journey.expect("approval policy enabled", policy["should_approval"], True)
    live = journey.release(draft)
    journey.healthy(1, live)
    journey.offline(live)
    journey.api("DELETE", journey.lifecycle)
    journey.api("GET", journey.bot, 404)


@e2e_case(
    id="BACKEND-PUBLISH-006",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /api/service-bot/publish/update-service-bot-config",
        "POST /api/service-bot/publish/{publish_id}/scale",
    ],
    summary="Publish a service Bot with two distinct healthy online instances registered in BaaS",
)
def test_dual_instance_release(release_journey, resource_registry):
    journey = release_journey.register_resources(resource_registry)
    draft = journey.create()
    journey.set_count(2)
    live = journey.release(draft)
    journey.scale(live, 2)
    instances = journey.healthy(2, live)
    assert len({row["id"] for row in instances}) == 2


@e2e_case(
    id="BACKEND-PUBLISH-007",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "GET /api/service-bot/publish/{publish_id}/can-rollback",
        "POST /api/service-bot/publish/{publish_id}/rollback",
    ],
    summary="Publish two service-Bot versions, roll back to the previous version and verify its live runtime",
)
def test_version_rollback(release_journey, resource_registry):
    journey = release_journey.register_resources(resource_registry)
    v1 = journey.release(journey.create())
    journey.healthy(1, v1)
    progress_path = f"{journey.lifecycle}/{v1['publication_id']}/progress"
    prior_workflow = journey.api("GET", progress_path)["publish_id"]
    draft_handle = journey.binding("draft", None)
    draft_workflows = {row["id"] for row in journey.draft_workflows(draft_handle)}
    v2 = journey.api("POST", f"{journey.lifecycle}/{v1['publication_id']}/upgrade")
    journey.expect(
        "successor draft and live predecessor",
        (v2["status"], v2["version"], v2["live_version"]),
        ("draft", v1["version"] + 1, v1["version"]),
    )
    journey.wait_for_upgraded_draft(draft_workflows)
    live_v2 = journey.release(v2, live_before=v1["version"])
    journey.healthy(1, live_v2)
    path = f"/{v2['publication_id']}"
    allowed = journey.owner("GET", path + "/can-rollback", authenticated=True)
    journey.expect(
        "rollback target",
        (
            allowed["can_rollback"],
            allowed["target_publish_id"],
            allowed["target_version"],
        ),
        (True, v1["publication_id"], v1["version"]),
    )
    rollback = journey.owner("POST", path + "/rollback", authenticated=True)
    journey.expect(
        "rollback acknowledgement identifies source and target",
        (
            rollback["rolled_back_publish_id"],
            rollback["target_publish_id"],
            rollback["target_version"],
        ),
        (v2["publication_id"], v1["publication_id"], v1["version"]),
    )
    restored = journey.wait_for_card(v1, "running")
    current = journey.wait_for_card(v2, "draft")
    journey.expect(
        "previous version restored as live",
        (restored["version"], current["live_version"]),
        (v1["version"], v1["version"]),
    )
    guard = journey.owner(
        "GET", f"/{v1['publication_id']}/can-rollback", authenticated=True
    )
    journey.expect(
        "restored version cannot roll back again", guard["can_rollback"], False
    )
    progress = journey.api("GET", progress_path)
    journey.expect(
        "rollback used a new successful BaaS workflow",
        (
            progress["publish_id"] != prior_workflow,
            progress["status"],
            progress["replica_shortfall"],
        ),
        (True, "SUCCESS", 0),
    )
    journey.healthy(1, restored)


@e2e_case(
    id="BACKEND-PUBLISH-008",
    suite="backend-publication",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/containers/{instance_id}/restart",
        "POST /api/service-bot/publish/{publish_id}/scale",
    ],
    summary="Restart one abnormal online instance while preserving the healthy peer and the live publication",
)
def test_restart_one_online_instance(release_journey, resource_registry):
    journey = release_journey.register_resources(resource_registry)
    draft = journey.create()
    journey.set_count(2)
    live = journey.release(draft)
    journey.scale(live, 2)
    target, peer = journey.healthy(2, live)
    restart_path = f"{journey.containers}/{target['id']}/restart"
    journey.api("POST", restart_path, 409)
    before_fault = {row["id"]: row["provider_instance_id"] for row in (target, peer)}
    journey.expect(
        "healthy restart leaves online instances unchanged",
        {row["id"]: row["provider_instance_id"] for row in journey.healthy(2, live)},
        before_fault,
    )
    target_pod = journey.instance_pod(target)
    peer_pod = journey.instance_pod(peer)
    journey.stop_instance_engine(target_pod["name"])

    def fault_isolated():
        rows = journey.api("GET", journey.containers)["instances"]
        states = {row["id"]: row["status"] for row in rows}
        return states == {target["id"]: "abnormal", peer["id"]: "healthy"}, states

    journey.wait(fault_isolated, "target abnormal and peer healthy")
    result = journey.api("POST", restart_path, 202)
    journey.expect(
        "restart accepted for target",
        (result["accepted"], result["instance_id"]),
        (True, target["id"]),
    )
    assert result["publish_id"], "restart did not report a real BaaS workflow"
    journey.restart_workflow(result["publish_id"], target["id"])
    after = {row["id"]: row for row in journey.healthy(2, live)}
    journey.expect(
        "same devices healthy after restart",
        sorted(after),
        sorted((target["id"], peer["id"])),
    )
    journey.expect(
        "peer runtime unchanged",
        (after[peer["id"]]["provider_instance_id"], after[peer["id"]]["created_at"]),
        (peer["provider_instance_id"], peer["created_at"]),
    )
    journey.expect(
        "selected instance Pod replaced",
        journey.instance_pod(after[target["id"]])["uid"] != target_pod["uid"],
        True,
    )
    journey.expect(
        "peer Pod unchanged",
        journey.instance_pod(after[peer["id"]])["uid"],
        peer_pod["uid"],
    )
    current = journey.wait_for_card(live, "running")
    journey.expect(
        "same live publication version", current["live_version"], live["version"]
    )
