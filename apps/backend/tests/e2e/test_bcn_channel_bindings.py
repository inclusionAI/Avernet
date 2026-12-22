from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-BCN-001",
    suite="backend-bcn-channel-bindings",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/channels/bcn-bindings",
        "POST /openapi/v1/bots/{bot_id}/channels/bcn-bindings",
        "DELETE /openapi/v1/bots/{bot_id}/channels/bcn-bindings/{binding_id}",
    ],
    summary="Reject a caller claiming another user's identity on BCN binding operations",
)
def test_bcn_bindings_reject_caller_identity_mismatch(
    signed_api, resource_registry, e2e_recorder
):
    call, actor = signed_api
    path = "/openapi/v1/bots/bcn-e2e-bot/channels/bcn-bindings"
    body = {
        "robot_code": "e2e-robot",
        "client_id": "e2e-app",
        "client_secret": "fixture",
    }
    for method, target, payload in (
        ("GET", path, None),
        ("POST", path, body),
        ("DELETE", path + "/e2e-binding", None),
    ):
        response = call(
            method,
            target,
            403,
            actor=actor,
            query={"user_id": f"other-{actor}"},
            body=payload,
            raw=True,
        )
        e2e_recorder.expect(
            f"{method} returns no binding data", response.json()["data"], None
        )
