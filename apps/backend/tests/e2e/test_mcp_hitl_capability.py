"""Black-box contract for the HITL capability verdict route."""

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-HITL-001",
    layer="service-api",
    suite="backend-hitl-capability",
    state="draft",
    covers=["GET /api/mcp/hitl-capability"],
    summary="Resolve a native and an unsupported engine's HITL verdict and reject a missing engine type",
)
def test_hitl_capability_surface(legacy_signed_api, e2e_recorder):
    call, _ = legacy_signed_api
    path = "/api/mcp/hitl-capability"

    status, payload = call("GET", path, query={"engine_type": "hermes"})
    e2e_recorder.expect(
        "hermes resolves to the native HITL contract",
        (status, payload["supported"], payload["status"], payload["tool_name"]),
        (200, True, "native", "hitl_request"),
    )

    status, payload = call("GET", path, query={"engine_type": "deepseek_harness"})
    e2e_recorder.expect(
        "unsupported engine is not advertised as supported",
        (status, payload["supported"], payload["status"]),
        (200, False, "not_integrated"),
    )
    assert "hx410025" in payload["guidance"]

    _, invalid = call("GET", path, 422)
    assert any(error["loc"][-1] == "engine_type" for error in invalid["detail"])
