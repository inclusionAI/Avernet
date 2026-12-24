"""End-to-end golden coverage for service-Bot release acceptance and BaaS alignment."""

from __future__ import annotations

import os

from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import ensure_owner_baseline_bot
from tests.e2e.service_bot_release_support import (
    BAAS_BOTS,
    release_journey as release_journey,
)


@e2e_case(
    id="BACKEND-GOLDEN-RELEASE-ACCEPTANCE-001",
    suite="backend-release-acceptance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots",
        "GET /openapi/v1/bots/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/approval",
        "PUT /openapi/v1/bots/{bot_id}/lifecycle/approval",
        "POST /openapi/v1/bots/{bot_id}/editors",
        "DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}",
        "GET /openapi/v1/bots/{bot_id}/edit-lock",
        "POST /openapi/v1/bots/{bot_id}/edit-lock",
        "DELETE /openapi/v1/bots/{bot_id}/edit-lock",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/cancel-staging",
        "DELETE /openapi/v1/bots/{bot_id}/lifecycle",
        "GET /api/service-bot/publish/{bot_id}/binding",
    ],
    summary=(
        "Persist service-Bot draft, approval policy, and edit lock, accept prestable "
        "release with cross-service BaaS alignment, then retract and delete to verify "
        "Backend and BaaS convergence"
    ),
)
def test_release_acceptance_and_baas_convergence(
    release_journey, sim_api, resource_registry, e2e_recorder
):
    ensure_owner_baseline_bot(sim_api, e2e_recorder)
    journey = release_journey.register_resources(resource_registry)

    # 1. Create service Bot draft and verify Backend + BaaS draft runtime alignment.
    draft = journey.create()
    publication_id = draft["publication_id"]
    journey.expect(
        "initial draft persistence",
        (
            draft["version"],
            draft["status"],
            draft["internal_status"],
            draft["live_version"],
            "publish_staging" in draft["available_actions"],
            "delete" in draft["available_actions"],
        ),
        (1, "draft", "draft", None, True, True),
    )

    draft_handle = journey.binding("draft", None)
    draft_baas_resp = journey.baas_read(f"{BAAS_BOTS}/{draft_handle}")
    assert draft_baas_resp.status_code == 200, (
        f"draft BaaS detail readback: HTTP {draft_baas_resp.status_code}"
    )
    draft_baas = draft_baas_resp.json()["data"]
    journey.expect(
        "draft BaaS runtime aligns with Backend binding",
        (draft_baas["status"], journey.owns_name(draft_baas["name"])),
        ("ACTIVE", True),
    )

    # 2. Persist approval policy without mutating the draft version card.
    approval_path = journey.lifecycle + "/approval"
    journey.api("GET", approval_path)
    updated_policy = journey.api("PUT", approval_path, body={"should_approval": True})
    persisted_policy = journey.api("GET", approval_path)
    journey.expect(
        "approval policy persisted on service Bot",
        (
            updated_policy["should_approval"],
            persisted_policy["bot_id"],
            persisted_policy["should_approval"],
        ),
        (True, journey.bot_id, True),
    )
    (card_after_policy,) = journey.cards()
    journey.expect(
        "policy write preserves initial draft identity",
        (
            card_after_policy["publication_id"],
            card_after_policy["version"],
            card_after_policy["status"],
        ),
        (publication_id, 1, "draft"),
    )

    # 3. Add collaborator so the draft edit lock actively gates release acceptance.
    other_staff_id = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    editors_path = journey.bot + "/editors"
    lock_path = journey.bot + "/edit-lock"
    member = journey.api(
        "POST",
        editors_path,
        201,
        body={"editor_user_id": other_staff_id, "role": "member"},
    )

    def remove_editor():
        status, envelope = journey.read_backend(editors_path)
        if status == 404:
            return
        assert status == 200, f"cleanup editor readback: HTTP {status}"
        if any(row["id"] == member["id"] for row in envelope["data"]["items"]):
            journey.api("DELETE", f"{editors_path}/{member['id']}")

    resource_registry.register(
        "release acceptance editor", str(member["id"]), remove_editor
    )

    # Release the default owner lock so we can prove an unlocked collaborative Bot
    # rejects release advancement with HTTP 423 until the lock is re-acquired.
    journey.api("DELETE", lock_path)
    lock_before = journey.api("GET", lock_path)
    journey.expect(
        "collaborative Bot requires edit lock before advancing",
        (
            lock_before["locked"],
            lock_before["has_collaborators"],
            lock_before["need_lock"],
        ),
        (False, True, True),
    )

    # Advancing without holding the edit lock must be rejected with HTTP 423.
    journey.api(
        "POST", journey.lifecycle + "/advance", 423, body={"stage": "prestable"}
    )
    (card_after_423,) = journey.cards()
    journey.expect(
        "locked advance leaves draft untouched",
        (
            card_after_423["publication_id"],
            card_after_423["status"],
            card_after_423["internal_status"],
        ),
        (publication_id, "draft", "draft"),
    )

    acquired = journey.api("POST", lock_path)
    lock_persisted = journey.api("GET", lock_path)
    journey.expect(
        "owner edit lock persisted",
        (
            acquired["locked"],
            acquired["acquired"],
            acquired["holder_user_id"],
            lock_persisted["locked"],
            lock_persisted["holder_user_id"],
            lock_persisted["is_owner_holder"],
        ),
        (True, True, sim_api.staff_id, True, sim_api.staff_id, True),
    )

    # 4. Accept release into prestable and cross-check Backend persistence against BaaS.
    ack = journey.api(
        "POST", journey.lifecycle + "/advance", 202, body={"stage": "prestable"}
    )
    journey.expect(
        "prestable release accepted",
        (
            ack["bot_id"],
            ack["publication_id"],
            ack["action"],
            ack["accepted"],
            ack["operation_status"],
        ),
        (journey.bot_id, publication_id, "publish_staging", True, "pending"),
    )
    staged = journey.wait_for_card(draft, "prestable")
    journey.expect(
        "prestable card persisted without promoting live version",
        (
            staged["publication_id"],
            staged["version"],
            staged["status"],
            staged["internal_status"],
            staged["live_version"],
            "cancel_staging" in staged["available_actions"],
            "publish_online" in staged["available_actions"],
        ),
        (publication_id, 1, "prestable", "validating", None, True, True),
    )

    progress_path = f"{journey.lifecycle}/{publication_id}/progress"
    progress = journey.api("GET", progress_path)
    baas_publish_id = progress["publish_id"]
    assert baas_publish_id, "Backend progress did not record a BaaS publish_id"
    journey.expect(
        "Backend verify workflow settled",
        (progress["status"], progress["replica_shortfall"]),
        ("SUCCESS", 0),
    )

    verify_handle = journey.binding("verify", staged)
    journey.expect(
        "verify runtime uses a distinct BaaS Bot from draft",
        verify_handle != draft_handle,
        True,
    )

    verify_bot_resp = journey.baas_read(f"{BAAS_BOTS}/{verify_handle}")
    assert verify_bot_resp.status_code == 200, (
        f"verify BaaS detail readback: HTTP {verify_bot_resp.status_code}"
    )
    verify_bot = verify_bot_resp.json()["data"]
    journey.expect(
        "BaaS verify Bot active and owned by this service Bot",
        (verify_bot["status"], journey.owns_name(verify_bot["name"])),
        ("ACTIVE", True),
    )

    verify_devices_resp = journey.baas_read(f"{BAAS_BOTS}/{verify_handle}/devices")
    assert verify_devices_resp.status_code == 200, (
        f"verify BaaS devices readback: HTTP {verify_devices_resp.status_code}"
    )
    active_verify_devices = [
        row["device_uuid"]
        for batch in verify_devices_resp.json()["data"]
        for row in batch["items"]
        if row["status"] == "ACTIVE"
    ]
    journey.expect(
        "BaaS verify runtime has active device instance",
        len(active_verify_devices) >= 1,
        True,
    )

    baas_wf_resp = journey.baas_read(
        f"/api/v1/publishes/{baas_publish_id}/progress",
        params={"include_devices": "true"},
    )
    assert baas_wf_resp.status_code == 200, (
        f"BaaS publish workflow readback: HTTP {baas_wf_resp.status_code}"
    )
    baas_wf = baas_wf_resp.json()["data"]
    journey.expect(
        "BaaS workflow progress aligns with Backend publication record",
        (baas_wf["status"], baas_wf["replica_shortfall"]),
        (progress["status"], progress["replica_shortfall"]),
    )

    containers = journey.api("GET", journey.containers, allow_unpublished="true")
    journey.expect(
        "prestable acceptance keeps online runtime empty",
        (containers["summary"]["total"], containers["instances"]),
        (0, []),
    )
    journey.expect(
        "approval policy survives prestable transition",
        journey.api("GET", approval_path)["should_approval"],
        True,
    )

    # 5. Retract prestable back to draft and verify stale workflow cleanup.
    cancel_ack = journey.api("POST", journey.lifecycle + "/cancel-staging", 202)
    journey.expect(
        "cancel-staging accepted",
        (
            cancel_ack["bot_id"],
            cancel_ack["publication_id"],
            cancel_ack["action"],
            cancel_ack["accepted"],
            cancel_ack["operation_status"],
        ),
        (journey.bot_id, publication_id, "cancel_staging", True, "pending"),
    )
    retracted = journey.wait_for_card(draft, "draft")
    journey.expect(
        "retracted publication converged to draft",
        (
            retracted["publication_id"],
            retracted["version"],
            retracted["status"],
            retracted["internal_status"],
            retracted["live_version"],
            "publish_staging" in retracted["available_actions"],
            "delete" in retracted["available_actions"],
        ),
        (publication_id, 1, "draft", "draft", None, True, True),
    )
    journey.api("GET", progress_path, 409)
    journey.expect(
        "approval policy preserved after cancel-staging",
        journey.api("GET", approval_path)["should_approval"],
        True,
    )

    released = journey.api("DELETE", lock_path)
    journey.expect("edit lock released", released["released"], True)
    journey.api("DELETE", f"{editors_path}/{member['id']}")
    lock_after_cleanup = journey.api("GET", lock_path)
    journey.expect(
        "lock and collaborator state cleared",
        (
            lock_after_cleanup["locked"],
            lock_after_cleanup["has_collaborators"],
            lock_after_cleanup["need_lock"],
        ),
        (False, False, False),
    )

    # 6. Delete the draft and verify Backend + BaaS consistency convergence and cleanup.
    journey.api("DELETE", journey.lifecycle)
    journey.api("GET", journey.bot, 404)
    journey.api("GET", journey.lifecycle, 404)

    def baas_handles_converged():
        states = {}
        for label, handle in (("draft", draft_handle), ("verify", verify_handle)):
            detail = journey.baas_read(f"{BAAS_BOTS}/{handle}")
            devices = journey.baas_read(f"{BAAS_BOTS}/{handle}/devices")
            assert detail.status_code in (200, 404), (
                f"{label} BaaS detail convergence: HTTP {detail.status_code}"
            )
            assert devices.status_code in (200, 404), (
                f"{label} BaaS devices convergence: HTTP {devices.status_code}"
            )
            if (detail.status_code, devices.status_code) == (404, 404):
                states[label] = "absent"
            else:
                bot_state = (
                    detail.json()["data"]["status"]
                    if detail.status_code == 200
                    else "absent"
                )
                active_devices = (
                    [
                        row["device_uuid"]
                        for batch in devices.json()["data"]
                        for row in batch["items"]
                        if row["status"] == "ACTIVE"
                    ]
                    if devices.status_code == 200
                    else []
                )
                if label == "verify" and bot_state == "STOPPED" and not active_devices:
                    states[label] = "stopped_no_active_devices"
                else:
                    states[label] = f"{bot_state}/active:{len(active_devices)}"
        done = states["draft"] == "absent" and states["verify"] in (
            "absent",
            "stopped_no_active_devices",
        )
        return done, states

    converged = journey.wait(
        baas_handles_converged,
        "draft absent and verify stopped/absent in BaaS after draft deletion",
    )
    journey.expect(
        "BaaS draft absent and verify stopped with zero active devices",
        (
            converged["draft"],
            converged["verify"] in ("absent", "stopped_no_active_devices"),
        ),
        ("absent", True),
    )
