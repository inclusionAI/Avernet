"""Backend Bot lifecycle OpenAPI E2E cases (draft until verified on Simulator)."""

from __future__ import annotations

import os

from avernet_e2e.marker import e2e_case
from avernet_e2e.recorder import E2ERecorder
from avernet_e2e.sim_client import SimApiClient


@e2e_case(
    id="BACKEND-BOT-001",
    layer="simulator",
    suite="backend-bot-lifecycle",
    covers=[
        "POST /openapi/v1/bots/with-manifest",
        "GET /openapi/v1/bots/{bot_id}/with-manifest/status",
        "GET /openapi/v1/bots/{bot_id}",
        "DELETE /openapi/v1/bots/{bot_id}",
    ],
    state="draft",
    summary="Create Bot via OpenAPI manifest to READY and verify exact public readback",
)
def test_create_bot_with_manifest_to_ready(
    sim_api: SimApiClient,
    e2e_recorder: E2ERecorder,
) -> None:
    """Create a Bot via OpenAPI manifest, wait for READY, and verify exact readback."""
    status, body, bot_id = sim_api.create_bot_with_manifest()
    e2e_recorder.expect("create_status_202", status, 202, note=f"body={body!r}")
    e2e_recorder.expect("bot_id_non_empty", bool(bot_id), True)

    final_state = sim_api.wait_bot_terminal(bot_id, timeout=180.0)
    e2e_recorder.expect("reach_ready", final_state, "READY")

    read_status, detail_env = sim_api.get_bot(bot_id)
    e2e_recorder.expect("get_bot_200", read_status, 200)
    detail = detail_env.get("data", {}) if isinstance(detail_env, dict) else {}
    e2e_recorder.expect("readback_bot_id", detail.get("bot_id"), bot_id)
    e2e_recorder.expect("readback_engine", detail.get("engine"), "openclaw")
    e2e_recorder.expect(
        "readback_owner_entity", detail.get("owner_entity_id"), sim_api.staff_id
    )


@e2e_case(
    id="BACKEND-BOT-002",
    layer="simulator",
    suite="backend-bot-lifecycle",
    covers=[
        "GET /openapi/v1/bots/{bot_id}",
    ],
    state="draft",
    summary="Reject non-owner access to private Bot detail with 403 and zero payload leak",
)
def test_non_owner_cannot_read_private_bot(
    sim_api: SimApiClient,
    e2e_recorder: E2ERecorder,
) -> None:
    """Verify non-owner access to an unshared Bot is rejected with 403."""
    status, _, bot_id = sim_api.create_bot_with_manifest(name_prefix="sim-e2e-authz")
    e2e_recorder.expect("create_status_202", status, 202)
    final_state = sim_api.wait_bot_terminal(bot_id, timeout=180.0)
    e2e_recorder.expect("reach_ready", final_state, "READY")

    other_staff = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    other_client = sim_api.clone_as(staff_id=other_staff, nick_name="sim_other")
    deny_status, deny_body = other_client.get_bot(bot_id, owner_id=sim_api.staff_id)
    e2e_recorder.expect("non_owner_rejected_403", deny_status, 403)
    has_data = bool(isinstance(deny_body, dict) and deny_body.get("data"))
    e2e_recorder.expect("no_bot_payload_leaked", has_data, False)


@e2e_case(
    id="BACKEND-BOT-003",
    layer="simulator",
    suite="backend-bot-lifecycle",
    state="draft",
    covers=["PUT /openapi/v1/bots/{bot_id}", "GET /openapi/v1/bots/{bot_id}"],
    summary="Update bot metadata and verify ownership and identity survive",
)
def test_update_description(bot_path, api, sim_api, e2e_recorder):
    description = "Updated " + sim_api.run_id
    api("PUT", bot_path, body={"bot_desc": description})
    detail = api("GET", bot_path)
    e2e_recorder.expect("updated description", detail["bot_desc"], description)
    e2e_recorder.expect("same owner", detail["owner_entity_id"], sim_api.staff_id)
    e2e_recorder.expect("same bot", detail["bot_id"], bot_path.rsplit("/", 1)[1])
