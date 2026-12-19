import json

from avernet_e2e.marker import e2e_case

from .http_contract import bearer, expect_json

ADMIN_KEYS = "/api/v1/admin/api-keys"


@e2e_case(
    id="BAAS-KEY-001",
    layer="service-api",
    suite="baas-auth",
    state="ready",
    covers=[
        "POST /api/v1/admin/api-keys",
        "GET /api/v1/admin/api-keys/{api_key_prefix}",
        "GET /api/v1/admin/api-keys/{api_key_prefix}/allowed-bots",
        "POST /api/v1/admin/api-keys/{api_key_prefix}/allowed-bots/grant",
        "POST /api/v1/admin/api-keys/{api_key_prefix}/allowed-bots/revoke",
        "PATCH /api/v1/admin/api-keys/{api_key_prefix}/status",
        "GET /openapi/v1/runs/{run_id}",
        "GET /openapi/v1/sessions",
        "POST /openapi/v1/messages",
        "POST /openapi/v1/messages/stream",
        "POST /openapi/v1/runs",
        "GET /api/v1/sandbox-device/active-sandboxes",
    ],
    summary="Reconcile Bot grants, enforce streaming scope, and reject a revoked key on first use",
)
def test_api_key_policy_and_revocation(baas_api, resource_registry, e2e_recorder):
    run_id = e2e_recorder.case_run_id
    app_id = f"e2e-{run_id}"
    run_path = f"/openapi/v1/runs/{run_id}"
    e2e_recorder.expect(
        "missing Bearer token",
        expect_json(baas_api.get(run_path), 401)["detail"]["code"],
        40101,
    )

    def issue_key(identifier):
        key = expect_json(
            baas_api.post(ADMIN_KEYS, json={"app_type": "app", "app_id": identifier})
        )["data"]
        path = f"{ADMIN_KEYS}/{key['api_key_prefix']}"
        auth = bearer(key["api_key"])

        def revoke_key():
            detail = expect_json(baas_api.get(path))["data"]
            if detail["status"] != "REVOKED":
                expect_json(baas_api.patch(path + "/status", json={"action": "revoke"}))
            assert expect_json(baas_api.get(path))["data"]["status"] == "REVOKED"

        # Revocation is the public cleanup contract. The admin audit row stays visible.
        resource_registry.register("API key", key["api_key_prefix"], revoke_key)
        return path, auth, revoke_key

    path, auth, _ = issue_key(app_id)
    detail = expect_json(baas_api.get(path))["data"]
    e2e_recorder.expect(
        "active key metadata", (detail["app_id"], detail["status"]), (app_id, "ACTIVE")
    )
    e2e_recorder.expect("key material is write-only", "api_key" in detail, False)
    body = {"bot_id": f"{app_id}:e2e-owner"}
    e2e_recorder.expect(
        "initial grant set",
        expect_json(baas_api.get(path + "/allowed-bots"))["data"]["allowed_bots"],
        [],
    )
    expect_json(baas_api.post(path + "/allowed-bots/grant", json=body))
    expect_json(baas_api.post(path + "/allowed-bots/grant", json=body))
    e2e_recorder.expect(
        "idempotent grant",
        expect_json(baas_api.get(path + "/allowed-bots"))["data"]["allowed_bots"],
        [body["bot_id"]],
    )
    stream_path = "/openapi/v1/messages/stream"
    stream_body = {**body, "message": "E2E scope check"}
    stream = baas_api.post(stream_path, json=stream_body, headers=auth)
    e2e_recorder.expect("granted stream HTTP status", stream.status_code, 200)
    e2e_recorder.expect(
        "granted stream media type",
        stream.headers["content-type"].split(";", 1)[0],
        "text/event-stream",
    )
    event, payload, *_ = stream.text.splitlines()
    ready = json.loads(payload.removeprefix("data: "))
    e2e_recorder.expect(
        "stream opens with a message and session identity",
        (event, bool(ready["message_id"]), bool(ready["session_id"])),
        ("event: ready", True, True),
    )
    allowed = expect_json(
        baas_api.get("/openapi/v1/sessions", params=body, headers=auth), 400
    )
    e2e_recorder.expect(
        "granted Bot reaches session resolution", allowed["detail"]["code"], 60001
    )
    e2e_recorder.expect(
        "authenticated run lookup",
        expect_json(
            baas_api.get(run_path, headers=auth),
            404,
        )["detail"]["code"],
        40401,
    )

    expect_json(baas_api.post(path + "/allowed-bots/revoke", json=body))
    e2e_recorder.expect(
        "grant withdrawn",
        expect_json(baas_api.get(path + "/allowed-bots"))["data"]["allowed_bots"],
        [],
    )
    _, ungranted_auth, _ = issue_key(app_id + "-ungranted")
    stream_denied = expect_json(
        baas_api.post(stream_path, json=stream_body, headers=ungranted_auth), 403
    )
    e2e_recorder.expect(
        "only the granted credential can open a stream for the Bot",
        stream_denied["detail"]["code"],
        40301,
    )
    other_bot = f"{app_id}-other:e2e-owner"
    denied = expect_json(
        baas_api.get(
            "/openapi/v1/sessions",
            params={"bot_id": other_bot},
            headers=auth,
        ),
        403,
    )
    e2e_recorder.expect(
        "scope denial names target", other_bot in denied["detail"]["message"], True
    )

    # A warmed credential can remain usable until its positive cache entry expires.
    # Exercise the first-use decision separately so CI does not wait out the TTL.
    _, cold_auth, revoke_cold_key = issue_key(app_id + "-cold")
    revoke_cold_key()
    e2e_recorder.expect(
        "revoked key rejected by cold auth",
        expect_json(
            baas_api.get(run_path, headers=cold_auth),
            401,
        )["detail"]["code"],
        40103,
    )

    message = expect_json(
        baas_api.post("/openapi/v1/messages", json={}, headers=auth), 422
    )
    e2e_recorder.expect(
        "message request requires a Bot",
        ["body", "bot_id"] in [error["loc"] for error in message["detail"]],
        True,
    )
    run = expect_json(baas_api.post("/openapi/v1/runs", json={}, headers=auth), 422)
    e2e_recorder.expect(
        "run request requires a message", run["detail"][0]["loc"], ["body", "message"]
    )
    sandbox = expect_json(
        baas_api.get(
            "/api/v1/sandbox-device/active-sandboxes",
            params={"table_type": "baas"},
            headers=auth,
        ),
        403,
    )
    e2e_recorder.expect(
        "application key cannot inspect sandbox inventory",
        sandbox["detail"]["error_code"],
        "FORBIDDEN",
    )


@e2e_case(
    id="BAAS-GATEWAY-001",
    layer="service-api",
    suite="baas-auth",
    state="ready",
    covers=[
        "POST /openapi/v1/chat",
        "GET /openapi/v1/chat/messages/{message_id}",
        "GET /openapi/v1/chat/sessions/{session_id}",
        "GET /openapi/v1/chat/sessions/{session_id}/messages",
        "POST /bcn/downlink",
    ],
    summary="Reject unauthenticated gateway message and session requests and return BCN's own non-retryable error",
)
def test_gateway_and_bcn_auth_boundaries(baas_api, resource_registry, e2e_recorder):
    run_id = e2e_recorder.case_run_id
    for method, path in (
        ("POST", "/openapi/v1/chat"),
        ("GET", f"/openapi/v1/chat/messages/{run_id}"),
        ("GET", f"/openapi/v1/chat/sessions/{run_id}"),
        ("GET", f"/openapi/v1/chat/sessions/{run_id}/messages"),
    ):
        body = expect_json(baas_api.request(method, path), 401)
        e2e_recorder.expect(
            path, body["detail"], {"code": 40101, "message": "Token missing"}
        )

    error = expect_json(baas_api.post("/bcn/downlink", json={}), 401)["error"]
    e2e_recorder.expect(
        "BCN auth is terminal",
        (error["code"], error["retryable"]),
        ("unauthorized", False),
    )
