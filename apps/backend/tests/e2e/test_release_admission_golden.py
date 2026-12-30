"""Golden E2E coverage for service-Bot release admission guards (R3C1).

Verifies that rejected release admissions at the Backend OpenAPI boundary
never leak BaaS publish workflows, bindings, or device mutations, and never
disturb an already-live online version.
"""

from __future__ import annotations

import os

from avernet_e2e.marker import e2e_case
from avernet_e2e.sim_client import ensure_owner_baseline_bot
from tests.e2e.service_bot_release_support import (
    BAAS_BOTS,
    release_journey as release_journey,
)


def _card_snapshot(journey) -> list[tuple[int, int, str, str, int | None]]:
    return [
        (
            card["publication_id"],
            card["version"],
            card["status"],
            card["internal_status"],
            card["live_version"],
        )
        for card in journey.cards()
    ]


def _workflow_ids(journey, handle: str) -> list[int]:
    return sorted({row["id"] for row in journey.draft_workflows(handle)})


def _active_devices(journey, handle: str) -> list[str]:
    response = journey.baas_read(f"{BAAS_BOTS}/{handle}/devices")
    assert response.status_code == 200, (
        f"BaaS devices readback: HTTP {response.status_code}"
    )
    return sorted(
        row["device_uuid"]
        for batch in response.json()["data"]
        for row in batch["items"]
        if row["status"] == "ACTIVE"
    )


def _add_collaborator(journey, sim_api, resource_registry):
    other = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    editors_path = f"{journey.bot}/editors"
    member = journey.api(
        "POST",
        editors_path,
        201,
        body={"editor_user_id": other.staff_id, "role": "member"},
    )

    def remove_member():
        status, payload = journey.read_backend(editors_path)
        if status == 404:
            return
        assert status == 200, f"editor readback: HTTP {status}"
        items = (payload.get("data") or {}).get("items") or []
        if any(row["id"] == member["id"] for row in items):
            journey.api("DELETE", f"{editors_path}/{member['id']}")
        after = journey.api("GET", editors_path)["items"]
        assert member["id"] not in [row["id"] for row in after]

    resource_registry.register("editor", str(member["id"]), remove_member)
    return other, editors_path, member, remove_member


@e2e_case(
    id="BACKEND-GOLDEN-RELEASE-ADMISSION-001",
    suite="backend-release-admission-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/offline",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/cancel-staging",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/reset-to-draft",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/publish/precheck",
        "POST /openapi/v1/bots/{bot_id}/build-ignore",
        "POST /openapi/v1/bots/{bot_id}/editors",
        "GET /openapi/v1/bots/{bot_id}/editors",
        "DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}",
        "POST /openapi/v1/bots/{bot_id}/edit-lock",
        "GET /openapi/v1/bots/{bot_id}/edit-lock",
        "DELETE /openapi/v1/bots/{bot_id}/edit-lock",
        "DELETE /openapi/v1/bots/{bot_id}/lifecycle",
    ],
    summary=(
        "Reject invalid draft release admissions (stage order, build-ignore guard, "
        "edit lock) and verify zero BaaS workflow, binding or device leaks"
    ),
)
def test_draft_release_admission_guards_zero_baas_leak(
    release_journey, sim_api, resource_registry, e2e_recorder
):
    ensure_owner_baseline_bot(sim_api, e2e_recorder)
    journey = release_journey.register_resources(resource_registry)
    draft = journey.create()
    pub_id = draft["publication_id"]
    draft_handle = journey.binding("draft", None)

    cards_before = _card_snapshot(journey)
    draft_workflows_before = _workflow_ids(journey, draft_handle)
    draft_devices_before = _active_devices(journey, draft_handle)
    baas_bots_before = sorted(journey.discover_baas())

    # 1. Schema / payload validation at the release admission boundary.
    journey.api("POST", journey.lifecycle + "/advance", 422, body={"stage": "invalid"})
    journey.api(
        "POST", journey.bot + "/publish/precheck", 422, body={"stage": "invalid"}
    )

    # 2. Out-of-order lifecycle stage admission guards on an unpublished draft.
    for suffix, body, query in (
        ("/advance", {"stage": "online"}, {}),
        ("/offline", None, {}),
        ("/cancel-staging", None, {}),
        (f"/{pub_id}/upgrade", None, {}),
        (
            "/reset-to-draft",
            {"version": draft["version"]},
            {"entity_id": sim_api.staff_id},
        ),
    ):
        journey.api("POST", journey.lifecycle + suffix, 409, body=body, **query)

    # 3. Build-ignore admission guards: protect mandatory engine files and block traversal.
    for invalid_path in ("openclaw.json", "../escape"):
        journey.api(
            "POST",
            journey.bot + "/build-ignore",
            409,
            body={"operation": "add", "path": invalid_path},
        )

    # 4. Collaborative edit-lock admission gate (423 Locked) before staging.
    other, _, _, remove_member = _add_collaborator(journey, sim_api, resource_registry)
    lock_path = f"{journey.bot}/edit-lock"
    other_query = {"user_id": other.staff_id, "owner_id": sim_api.staff_id}

    journey.api("DELETE", lock_path)
    journey.expect(
        "edit lock initially free", journey.api("GET", lock_path)["locked"], False
    )
    journey.api(
        "POST", journey.lifecycle + "/advance", 423, body={"stage": "prestable"}
    )

    status, acquired = other.request("POST", lock_path, query=other_query)
    journey.expect(
        "collaborator acquired edit lock",
        (status, acquired["data"]["acquired"], acquired["data"]["holder_user_id"]),
        (200, True, other.staff_id),
    )
    journey.api(
        "POST", journey.lifecycle + "/advance", 423, body={"stage": "prestable"}
    )

    status, released = other.request("DELETE", lock_path, query=other_query)
    journey.expect(
        "collaborator released edit lock",
        (status, released["data"]["released"]),
        (200, True),
    )
    remove_member()

    # 5. Read-only publish preflight executes without mutating draft or target state.
    precheck = journey.api(
        "POST", journey.bot + "/publish/precheck", body={"stage": "verify"}
    )
    journey.expect(
        "preflight decision matches status",
        (
            precheck["status"] in {"PASS", "WARN"},
            precheck["decision"] == precheck["status"],
        ),
        (True, True),
    )
    items_by_id = {item["check_id"]: item for item in precheck["items"]}
    journey.expect(
        "preflight checked count and skipped unbound verify target",
        (
            "ARTIFACT_FILE_COUNT" in items_by_id,
            items_by_id["SYMLINK_CONFLICT"]["execution_status"],
        ),
        (True, "SKIPPED"),
    )

    # 6. Cross-service Backend + BaaS zero-leak assertions.
    journey.expect("lifecycle cards unchanged", _card_snapshot(journey), cards_before)
    journey.api("GET", f"{journey.lifecycle}/{pub_id}/progress", 409)
    journey.expect(
        "no online containers created",
        journey.api("GET", journey.containers, allow_unpublished="true")["instances"],
        [],
    )
    journey.expect(
        "draft binding unchanged", journey.binding("draft", None), draft_handle
    )
    journey.expect(
        "no leaked BaaS Bots created", sorted(journey.discover_baas()), baas_bots_before
    )
    journey.expect(
        "no leaked BaaS draft workflows",
        _workflow_ids(journey, draft_handle),
        draft_workflows_before,
    )
    journey.expect(
        "draft BaaS active devices unchanged",
        _active_devices(journey, draft_handle),
        draft_devices_before,
    )
    journey.expect(
        "draft BaaS runtime remains active",
        journey.draft_health(draft_handle),
        (True, "ACTIVE"),
    )

    # 7. Explicit deletion with 404 read-back (resource_registry also cleans BaaS/K8s).
    journey.api("DELETE", journey.lifecycle)
    journey.api("GET", journey.bot, 404)


@e2e_case(
    id="BACKEND-GOLDEN-RELEASE-ADMISSION-002",
    suite="backend-release-admission-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots",
        "GET /openapi/v1/bots/{bot_id}/lifecycle",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/advance",
        "POST /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/upgrade",
        "GET /openapi/v1/bots/{bot_id}/lifecycle/{publication_id}/progress",
        "DELETE /openapi/v1/bots/{bot_id}/lifecycle",
        "GET /openapi/v1/bots/{bot_id}/containers",
        "POST /openapi/v1/bots/{bot_id}/editors",
        "GET /openapi/v1/bots/{bot_id}/editors",
        "DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}",
        "POST /openapi/v1/bots/{bot_id}/edit-lock",
        "DELETE /openapi/v1/bots/{bot_id}/edit-lock",
    ],
    summary=(
        "Reject invalid v2 draft release admissions while preserving live v1 "
        "online runtime across Backend, BaaS and Kubernetes"
    ),
)
def test_v2_admission_rejection_preserves_live_v1_runtime(
    release_journey, sim_api, resource_registry
):
    journey = release_journey.register_resources(resource_registry)
    v1 = journey.release(journey.create())
    v1_instances_before = journey.healthy(1, v1)
    online_handle = journey.binding("online", v1)
    v1_pod_uid = journey.instance_pod(v1_instances_before[0])["uid"]
    v1_progress_path = f"{journey.lifecycle}/{v1['publication_id']}/progress"
    v1_progress_id = journey.api("GET", v1_progress_path)["publish_id"]
    online_workflows_before = _workflow_ids(journey, online_handle)

    draft_handle = journey.binding("draft", None)
    draft_workflows_pre_upgrade = _workflow_ids(journey, draft_handle)
    v2 = journey.api("POST", f"{journey.lifecycle}/{v1['publication_id']}/upgrade")
    journey.expect(
        "v2 draft created alongside live v1",
        (v2["status"], v2["version"], v2["live_version"]),
        ("draft", v1["version"] + 1, v1["version"]),
    )
    journey.wait_for_upgraded_draft(draft_workflows_pre_upgrade)

    cards_before = _card_snapshot(journey)
    draft_workflows_before = _workflow_ids(journey, draft_handle)
    baas_bots_before = sorted(journey.discover_baas())

    # 1. Reject out-of-order v2 promotion, duplicate upgrade, and live-service deletion.
    journey.api("POST", journey.lifecycle + "/advance", 409, body={"stage": "online"})
    journey.api("POST", f"{journey.lifecycle}/{v1['publication_id']}/upgrade", 409)
    journey.api("DELETE", journey.lifecycle, 409)

    # 2. Reject v2 prestable advance when another collaborator holds the edit lock.
    other, _, _, remove_member = _add_collaborator(journey, sim_api, resource_registry)
    lock_path = f"{journey.bot}/edit-lock"
    other_query = {"user_id": other.staff_id, "owner_id": sim_api.staff_id}

    journey.api("DELETE", lock_path)
    status, acquired = other.request("POST", lock_path, query=other_query)
    journey.expect(
        "collaborator acquired v2 edit lock",
        (status, acquired["data"]["acquired"], acquired["data"]["holder_user_id"]),
        (200, True, other.staff_id),
    )
    journey.api(
        "POST", journey.lifecycle + "/advance", 423, body={"stage": "prestable"}
    )

    status, released = other.request("DELETE", lock_path, query=other_query)
    journey.expect(
        "collaborator released v2 edit lock",
        (status, released["data"]["released"]),
        (200, True),
    )
    remove_member()

    # 3. Cross-service Backend + BaaS + Kubernetes preservation assertions.
    journey.expect(
        "v1 running and v2 draft cards unchanged", _card_snapshot(journey), cards_before
    )
    journey.api("GET", f"{journey.lifecycle}/{v2['publication_id']}/progress", 409)
    v1_progress_after = journey.api("GET", v1_progress_path)
    journey.expect(
        "v1 publish workflow unchanged",
        (v1_progress_after["publish_id"], v1_progress_after["status"]),
        (v1_progress_id, "SUCCESS"),
    )
    journey.expect(
        "no leaked BaaS Bots created", sorted(journey.discover_baas()), baas_bots_before
    )
    journey.expect(
        "no leaked BaaS draft workflows",
        _workflow_ids(journey, draft_handle),
        draft_workflows_before,
    )
    journey.expect(
        "no leaked BaaS online workflows",
        _workflow_ids(journey, online_handle),
        online_workflows_before,
    )

    v1_instances_after = journey.healthy(1, v1)
    journey.expect(
        "v1 online device identity preserved",
        [(row["id"], row["provider_instance_id"]) for row in v1_instances_after],
        [(row["id"], row["provider_instance_id"]) for row in v1_instances_before],
    )
    journey.expect(
        "v1 online runtime Pod undisturbed",
        journey.instance_pod(v1_instances_after[0])["uid"],
        v1_pod_uid,
    )
