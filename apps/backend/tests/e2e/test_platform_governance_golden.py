"""R9C4: platform & tenant governance business effects on live Simulator runtimes.

Verifies observable cross-plane governance outcomes beyond HTTP 200 read checks:
1. Dormant Bot lifecycle governance: owner-only admission, real runtime device
   release (control-plane ``RECYCLED`` / ``is_ready=False`` / ``device_id=None``
   paired with runtime-plane HTTP 409 ``DeviceNotBoundError``), reactivation
   with Passport freeze/unfreeze roundtrip, engine recovery, live workspace
   write/readback, and post-delete 404 boundary enforcement.
2. Live diagnostic & harness governance probes: cross-tenant outsider isolation,
   asynchronous health-check and harness scan penetration into persisted history
   and dimension reports, runtime non-disruption, and post-delete 404 cleanup.
"""

from __future__ import annotations

import os

from avernet_e2e.golden import unique_marker
from avernet_e2e.marker import e2e_case


def _resolve_outsider_staff_id(owner_staff_id: str) -> str:
    outsider_id = os.environ.get("SIM_OUTSIDER_STAFF_ID", "003")
    if outsider_id == owner_staff_id:
        outsider_id = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    assert outsider_id != owner_staff_id, (
        "Simulator outsider staff_id must differ from owner staff_id"
    )
    return outsider_id


@e2e_case(
    id="BACKEND-GOLDEN-PLATFORM-GOVERNANCE-001",
    suite="backend-platform-governance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/recycle",
        "GET /openapi/v1/bots/{bot_id}/recycle-operations/{operation_id}",
        "POST /openapi/v1/bots/{bot_id}/activate",
        "GET /openapi/v1/bots/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/status",
        "GET /openapi/v1/bots/{bot_id}/passport",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "GET /openapi/v1/bots/{bot_id}/connection",
        "GET /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "PUT /openapi/v1/bots/{bot_id}/identity/{file_type}",
        "DELETE /openapi/v1/bots/{bot_id}",
    ],
    summary=(
        "Enforce owner-only dormant recycle that releases the live runtime device, "
        "verify runtime isolation while recycled, reactivate with Passport and engine "
        "recovery, and prove 404 cleanup"
    ),
)
def test_dormant_governance_runtime_lifecycle(
    request, api, sim_api, resource_registry, e2e_recorder
):
    bot_path = ""

    def verify_deleted_governance_boundary():
        if not bot_path:
            return
        api("GET", bot_path, 404)
        api("GET", bot_path + "/status", 404)
        api("POST", bot_path + "/recycle", 404)

    # Register before Bot provisioning so LIFO teardown deletes the Bot first,
    # then verifies all governance endpoints return 404 for the deleted scope.
    resource_registry.register(
        "Golden deleted dormant governance scope",
        "own bot lifecycle",
        verify_deleted_governance_boundary,
    )

    bot_path = request.getfixturevalue("golden_bot_path")
    bot_id = bot_path.rsplit("/", 1)[1]
    identity_path = bot_path + "/identity/SOUL"
    engine_status_path = bot_path + "/engine/status"

    original_soul = api("GET", identity_path)["content"]

    def restore_soul_if_ready():
        status, payload = sim_api.request(
            "GET", bot_path + "/status", query={"user_id": sim_api.staff_id}
        )
        if status == 200 and (payload.get("data") or {}).get("is_ready"):
            api("PUT", identity_path, body={"content": original_soul})
            assert api("GET", identity_path)["content"] == original_soul

    resource_registry.register(
        "Golden governance persona", identity_path, restore_soul_if_ready
    )

    # 1. Capture active pre-recycle control-plane, runtime, and Passport baseline.
    before_detail = api("GET", bot_path)
    before_status = api("GET", bot_path + "/status")
    before_engine = api("GET", engine_status_path)
    before_passport = api("GET", bot_path + "/passport")
    e2e_recorder.expect("pre-recycle bot active", before_detail["status"], "ACTIVE")
    e2e_recorder.expect(
        "pre-recycle runtime ready with bound device",
        (
            before_status["status"],
            before_status["is_ready"],
            bool(before_status["device_id"]),
        ),
        ("ACTIVE", True, True),
    )
    e2e_recorder.expect(
        "pre-recycle engine running",
        (before_engine["running"], before_engine["engine"]),
        (True, "openclaw"),
    )
    e2e_recorder.expect(
        "pre-recycle passport issued",
        (before_passport["bot_id"], bool(before_passport["passport_id"])),
        (bot_id, True),
    )

    # 2. Enforce owner-only governance boundary against a distinct Simulator user.
    outsider_id = _resolve_outsider_staff_id(sim_api.staff_id)
    outsider = sim_api.clone_as(staff_id=outsider_id)
    outsider_query = {"user_id": outsider_id, "owner_id": sim_api.staff_id}
    for action in ("recycle", "activate"):
        denied_status, denied_payload = outsider.request(
            "POST", f"{bot_path}/{action}", query=outsider_query
        )
        e2e_recorder.expect(
            f"outsider {action} refused", denied_status in (403, 404), True
        )
        e2e_recorder.expect(
            f"outsider {action} leaks no data", denied_payload.get("data"), None
        )
    e2e_recorder.expect(
        "outsider probes leave bot ready",
        api("GET", bot_path + "/status")["is_ready"],
        True,
    )

    # 3. Execute dormant recycle and verify real cross-plane runtime release.
    recycled = api("POST", bot_path + "/recycle")
    e2e_recorder.expect(
        "dormant recycle transitioned synchronously",
        (recycled["status"], recycled["changed"], recycled["operation_id"]),
        ("RECYCLED", True, None),
    )
    repeated_recycle = api("POST", bot_path + "/recycle")
    e2e_recorder.expect(
        "repeat recycle is idempotent",
        (
            repeated_recycle["status"],
            repeated_recycle["changed"],
            repeated_recycle["operation_id"],
        ),
        ("RECYCLED", False, None),
    )
    api("GET", bot_path + "/recycle-operations/" + sim_api.run_id, 404)

    recycled_detail = api("GET", bot_path)
    recycled_status = api("GET", bot_path + "/status")
    e2e_recorder.expect(
        "bot record marked RECYCLED", recycled_detail["status"], "RECYCLED"
    )
    e2e_recorder.expect(
        "recycle released device binding and readiness",
        (
            recycled_status["status"],
            recycled_status["is_ready"],
            recycled_status["device_id"],
        ),
        ("RECYCLED", False, None),
    )
    engine_while_recycled_status, engine_while_recycled_body = sim_api.request(
        "GET", engine_status_path, query={"user_id": sim_api.staff_id}
    )
    e2e_recorder.expect(
        "runtime engine unreachable while recycled",
        (engine_while_recycled_status, engine_while_recycled_body.get("data")),
        (409, None),
    )

    # 4. Reactivate the recycled Bot and verify Passport + engine + workspace recovery.
    activated = api("POST", bot_path + "/activate", 202)
    e2e_recorder.expect(
        "reactivation admitted",
        (activated["status"], activated["changed"]),
        ("REACTIVATING", True),
    )

    def read_reactivated_status():
        row = api("GET", bot_path + "/status")
        if row["status"] == "FAILED":
            return True, row
        return row["status"] == "ACTIVE" and row["is_ready"] is True, row

    recovered_status = sim_api.wait_until(
        read_reactivated_status, timeout=240, desc="reactivated Bot readiness"
    )
    e2e_recorder.expect(
        "reactivated Bot ready with live device",
        (
            recovered_status["status"],
            recovered_status["is_ready"],
            bool(recovered_status["device_id"]),
        ),
        ("ACTIVE", True, True),
    )
    e2e_recorder.expect(
        "same Bot identity restored to ACTIVE",
        (api("GET", bot_path)["bot_id"], api("GET", bot_path)["status"]),
        (bot_id, "ACTIVE"),
    )
    repeat_activate = api("POST", bot_path + "/activate")
    e2e_recorder.expect(
        "repeat activation is idempotent",
        (repeat_activate["status"], repeat_activate["changed"]),
        ("ACTIVE", False),
    )

    after_passport = api("GET", bot_path + "/passport")
    e2e_recorder.expect(
        "passport preserved across freeze and unfreeze",
        after_passport["passport_id"],
        before_passport["passport_id"],
    )

    def engine_running():
        status, payload = sim_api.request(
            "GET", engine_status_path, query={"user_id": sim_api.staff_id}
        )
        if status in (502, 503, 504):
            return False, status
        assert status == 200, f"GET {engine_status_path}: expected 200, got {status}"
        data = payload["data"]
        return bool(data["running"]), data

    after_engine = sim_api.wait_until(
        engine_running, timeout=120, desc="reactivated engine running"
    )
    e2e_recorder.expect(
        "reactivated engine serves openclaw",
        (after_engine["running"], after_engine["engine"]),
        (True, "openclaw"),
    )
    e2e_recorder.expect(
        "reactivated connection resolves openclaw",
        api("GET", bot_path + "/connection")["engine"],
        "openclaw",
    )

    marker = f"# Governance recovery marker: {unique_marker()}\n"
    api("PUT", identity_path, body={"content": marker})
    e2e_recorder.expect(
        "reactivated runtime accepts live persona write and readback",
        api("GET", identity_path)["content"],
        marker,
    )


@e2e_case(
    id="BACKEND-GOLDEN-PLATFORM-GOVERNANCE-002",
    suite="backend-platform-governance-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/diagnostics/health-check",
        "GET /openapi/v1/bots/{bot_id}/diagnostics/health",
        "POST /openapi/v1/bots/{bot_id}/harness/diagnose",
        "GET /openapi/v1/bots/{bot_id}/harness/dim-history",
        "GET /openapi/v1/bots/{bot_id}/harness/dim-report",
        "GET /openapi/v1/bots/{bot_id}/status",
        "DELETE /openapi/v1/bots/{bot_id}",
    ],
    summary=(
        "Run live diagnostic and harness probes against a ready Bot, reconcile "
        "persisted scan history and reports, isolate outsiders, and verify 404 "
        "scope cleanup"
    ),
)
def test_diagnostic_and_harness_governance_probes(
    request, api, sim_api, resource_registry, e2e_recorder
):
    bot_path = ""
    health_scan_ids: list[int] = []

    def verify_deleted_probe_scope():
        if not bot_path:
            return
        for scan_id in health_scan_ids:
            api("GET", bot_path + "/diagnostics/health", 404, scan_id=scan_id)
        api(
            "GET",
            bot_path + "/harness/dim-history",
            404,
            entity_id=sim_api.staff_id,
        )
        api(
            "GET",
            bot_path + "/harness/dim-report",
            404,
            entity_id=sim_api.staff_id,
        )

    resource_registry.register(
        "Golden deleted diagnostic governance scope",
        "own diagnostic and harness records",
        verify_deleted_probe_scope,
    )

    bot_path = request.getfixturevalue("golden_bot_path")
    bot_id = bot_path.rsplit("/", 1)[1]
    diag_base = bot_path + "/diagnostics"
    harness_base = bot_path + "/harness"
    entity_query = {"entity_id": sim_api.staff_id}

    baseline_history = api("GET", harness_base + "/dim-history", **entity_query)
    baseline_ids = {row["id"] for row in baseline_history["items"]}

    # 1. Verify cross-tenant outsider isolation across diagnostic and harness routes.
    outsider_id = _resolve_outsider_staff_id(sim_api.staff_id)
    outsider = sim_api.clone_as(staff_id=outsider_id)
    outsider_diag_query = {"user_id": outsider_id, "owner_id": sim_api.staff_id}
    outsider_harness_query = {"user_id": outsider_id, "entity_id": sim_api.staff_id}

    for method, route, query, body in (
        ("POST", diag_base + "/health-check", outsider_diag_query, None),
        ("GET", diag_base + "/health", outsider_diag_query, None),
        (
            "POST",
            harness_base + "/diagnose",
            {"user_id": outsider_id},
            {"entity_type": "staff", "entity_id": sim_api.staff_id},
        ),
        ("GET", harness_base + "/dim-history", outsider_harness_query, None),
        ("GET", harness_base + "/dim-report", outsider_harness_query, None),
    ):
        denied_status, denied_payload = outsider.request(
            method, route, query=query, body=body
        )
        e2e_recorder.expect(
            f"outsider denied on {method} {route.rsplit('/', 1)[1]}",
            denied_status in (403, 404),
            True,
        )
        e2e_recorder.expect(
            f"outsider receives no payload on {method} {route.rsplit('/', 1)[1]}",
            denied_payload.get("data"),
            None,
        )

    after_outsider_history = api("GET", harness_base + "/dim-history", **entity_query)
    e2e_recorder.expect(
        "outsider attempts do not mutate owner history",
        sorted({row["id"] for row in after_outsider_history["items"]}),
        sorted(baseline_ids),
    )

    # 2. Trigger live Bot health-check probe and reconcile persisted scan readback.
    health_accepted = api("POST", diag_base + "/health-check", 202)
    health_scan_id = health_accepted["scan_id"]
    health_scan_ids.append(health_scan_id)

    def health_finished():
        row = api("GET", diag_base + "/health", scan_id=health_scan_id)
        return row["status"] in ("scan_completed", "completed", "failed"), row

    def settle_health_scan():
        row = sim_api.wait_until(
            health_finished, timeout=240, desc="health-check cleanup settle"
        )
        assert row["status"] in ("scan_completed", "completed")

    resource_registry.register(
        "Golden health-check scan", str(health_scan_id), settle_health_scan
    )

    health_result = sim_api.wait_until(
        health_finished, timeout=240, desc="live health-check completion"
    )
    e2e_recorder.expect(
        "health-check persisted for own Bot",
        (health_result["found"], health_result["bot_id"], health_result["scan_id"]),
        (True, bot_id, health_scan_id),
    )
    e2e_recorder.expect(
        "health-check reached completed status",
        health_result["status"] in ("scan_completed", "completed"),
        True,
    )
    e2e_recorder.expect(
        "health-check produced real diagnostic check items",
        len(health_result["check_items"]) > 0,
        True,
    )

    latest_health = api("GET", diag_base + "/health")
    e2e_recorder.expect(
        "latest health readback matches own Bot",
        (latest_health["found"], latest_health["bot_id"]),
        (True, bot_id),
    )
    if health_result["status"] == "completed":
        e2e_recorder.expect(
            "latest completed health points to own scan",
            latest_health["scan_id"],
            health_scan_id,
        )

    # 3. Trigger asynchronous harness diagnosis and reconcile dim-history + dim-report.
    harness_started = api(
        "POST",
        harness_base + "/diagnose",
        body={"entity_type": "staff", "entity_id": sim_api.staff_id},
    )
    harness_scan_id = harness_started["scan_id"]
    e2e_recorder.expect("harness scan admitted", harness_started["status"], "scanning")

    def harness_finished():
        history = api("GET", harness_base + "/dim-history", **entity_query)
        row = next(
            (item for item in history["items"] if item["id"] == harness_scan_id),
            None,
        )
        if row is None:
            return False, None
        return row.get("status") in ("completed", "failed"), row

    def settle_harness_scan():
        row = sim_api.wait_until(
            harness_finished, timeout=240, desc="harness scan cleanup settle"
        )
        assert row is not None and row["status"] == "completed"

    resource_registry.register(
        "Golden harness scan", str(harness_scan_id), settle_harness_scan
    )

    harness_row = sim_api.wait_until(
        harness_finished, timeout=240, desc="harness scan completion"
    )
    e2e_recorder.expect(
        "harness scan completed and persisted to owner history",
        (
            harness_row["status"],
            harness_row["entity_id"],
            harness_row["bot_id"],
            harness_row["trigger_source"],
        ),
        ("completed", sim_api.staff_id, bot_id, "openapi"),
    )
    e2e_recorder.expect(
        "harness scan produced a distinct persisted record",
        harness_scan_id != health_scan_id and harness_scan_id not in baseline_ids,
        True,
    )

    dim_report = api("GET", harness_base + "/dim-report", **entity_query)
    e2e_recorder.expect(
        "dimension report scoped to own Bot and populated",
        (
            dim_report["bot_id"],
            dim_report["entity_id"],
            len(dim_report["items"]) > 0,
        ),
        (bot_id, sim_api.staff_id, True),
    )
    e2e_recorder.expect(
        "runtime remains ready after governance probes",
        api("GET", bot_path + "/status")["is_ready"],
        True,
    )
