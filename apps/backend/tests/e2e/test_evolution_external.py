"""Run against an enabled simulator with SIM_LEGACY_BASE_URL pointing to Backend."""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-EVOLUTION-001",
    suite="backend-evolution",
    layer="service-api",
    state="draft",
    covers=["POST /api/internal/evolution/v1/runs/{run_id}/external-events"],
    summary="A simulator user session cannot acknowledge a ClawEvolve callback",
)
def test_callback_requires_service_identity(sim_api):
    # Authentication must precede parsing and lookup, even for a nonexistent Run.
    path = "/api/internal/evolution/v1/runs/" + "0" * 32 + "/external-events"
    status, payload = sim_api.request("POST", path, body={})
    assert status == 401
    assert payload["detail"] == "Unauthorized"
    assert "action" not in payload
