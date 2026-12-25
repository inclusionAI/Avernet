from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-CALLER-001",
    suite="backend-caller-identity",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/caller-context",
        "PATCH /openapi/v1/bots/{bot_id}/clis/{cli_code}/call-type",
        "PATCH /openapi/v1/bots/{bot_id}/mcps/{server_code}/call-type",
        "GET /openapi/v1/bots/{bot_id}/caller-instance/status",
    ],
    summary="Personal bots preserve owner execution identity when caller overrides are requested",
)
def test_personal_bot_caller_guard(bot_path, api, sim_api, e2e_recorder):
    before = api("GET", bot_path + "/caller-context")
    e2e_recorder.expect(
        "personal Bot uses owner identity",
        (api("GET", bot_path)["bot_type"], before["bot_call_type"]),
        ("personal", "owner"),
    )
    for group in ("clis", "mcps"):
        api(
            "PATCH",
            f"{bot_path}/{group}/e2e-missing/call-type",
            409,
            body={"call_type": "caller"},
        )
    after = api("GET", bot_path + "/caller-context")
    e2e_recorder.expect("identity unchanged", after, before)
    state = api("GET", bot_path + "/caller-instance/status")
    e2e_recorder.expect("no caller allocated", state, {"exists": False, "alive": False})


@e2e_case(
    id="BACKEND-CALLER-002",
    suite="backend-caller-identity",
    layer="simulator",
    state="ready",
    covers=[
        "PATCH /openapi/v1/bots/{bot_id}/caller-instances/{caller_user_id}/token-expiry",
        "GET /openapi/v1/bots/{bot_id}/caller-instance/status",
    ],
    summary="Reject an expiry correction naming another operator and preserve caller allocation state",
)
def test_expiry_correction_actor_scope(bot_path, api, sim_api, e2e_recorder):
    before = api("GET", bot_path + "/caller-instance/status")
    status, envelope = sim_api.request(
        "PATCH",
        bot_path + f"/caller-instances/{sim_api.staff_id}/token-expiry",
        query={"user_id": "other-" + sim_api.run_id},
        body={
            "entity_id": sim_api.staff_id,
            "binding_id": 1,
            "expires_at": "2000-01-01T00:00:00Z",
            "expected_expires_at": None,
            "reason": "scope check",
        },
    )
    e2e_recorder.expect("actor mismatch", status, 403)
    e2e_recorder.expect("no binding information", envelope.get("data"), None)
    e2e_recorder.expect(
        "allocation unchanged", api("GET", bot_path + "/caller-instance/status"), before
    )


@e2e_case(
    id="BACKEND-CALLER-003",
    suite="backend-caller-identity",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/caller-instance/conversation-status",
        "POST /openapi/v1/bots/{bot_id}/caller-instance/restart",
    ],
    summary="Conversation Caller recovery rejects a different human subject without allocating an instance",
)
def test_conversation_caller_recovery_subject_guard(bot_path, api, sim_api, e2e_recorder):
    before = api("GET", bot_path + "/caller-instance/status")
    for method, suffix in (
        ("GET", "/caller-instance/conversation-status"),
        ("POST", "/caller-instance/restart"),
    ):
        status, envelope = sim_api.request(
            method, bot_path + suffix, query={"user_id": "other-" + sim_api.run_id},
        )
        e2e_recorder.expect(f"{method} subject mismatch", status, 403)
        e2e_recorder.expect(f"{method} no lifetime information", envelope.get("data"), None)
    e2e_recorder.expect(
        "allocation unchanged", api("GET", bot_path + "/caller-instance/status"), before
    )
