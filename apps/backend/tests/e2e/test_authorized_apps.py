from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GRANT-001",
    suite="backend-app-grants",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/authorized-apps",
        "GET /openapi/v1/bots/authorized-apps",
        "DELETE /openapi/v1/bots/authorized-apps/{app_id}",
    ],
    summary="Delegate one application twice and withdraw the single account grant",
)
def test_account_grant(signed_api, resource_registry, e2e_recorder):
    call, owner = signed_api
    apps = "/openapi/v1/bots/authorized-apps"
    app_id = 7123
    item = call("POST", apps, 201, application=app_id)

    def withdraw():
        path = f"{apps}/{app_id}"
        call("DELETE", path, application=app_id)
        call("DELETE", path, 404, application=app_id)
        assert call("GET", apps, application=app_id)["items"] == []

    resource_registry.register("app grant", f"{owner}/{app_id}", withdraw)
    again = call("POST", apps, 201, application=app_id)
    rows = call("GET", apps, application=app_id)["items"]
    e2e_recorder.expect("same delegation", again, item)
    e2e_recorder.expect(
        "single delegated app",
        [(r["app_id"], r["user_id"]) for r in rows],
        [(app_id, owner)],
    )


@e2e_case(
    id="BACKEND-APPROVAL-001",
    suite="backend-approval-modes",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/approvals/modes",
        "GET /openapi/v1/bots/approvals/{bot_id}/modes",
        "GET /openapi/v1/bots/{bot_id}/approvals/mode",
        "GET /openapi/v1/bots/approvals/{bot_id}/mode",
        "PUT /openapi/v1/bots/{bot_id}/approvals/mode",
        "PUT /openapi/v1/bots/approvals/{bot_id}/mode",
    ],
    summary="Set session approval mode on each API version and verify it through the other",
)
def test_session_approval_mode(bot_path, sim_api, api, track, e2e_recorder):
    session = api(
        "POST", bot_path + "/sessions", 201, body={"title": "Approval policy"}
    )
    key = session["session_id"]
    track("session", bot_path + "/sessions/" + key)
    modern = bot_path + "/approvals"
    legacy = "/openapi/v1/bots/approvals/" + bot_path.rsplit("/", 1)[1]
    modes = [m["value"] for m in api("GET", modern + "/modes")]
    e2e_recorder.expect(
        "compatibility modes",
        [m["value"] for m in api("GET", legacy + "/modes")],
        modes,
    )
    original = api("GET", modern + "/mode", session_key=key)["mode"]
    changed = next(m for m in modes if m != original)
    api("PUT", modern + "/mode", session_key=key, body={"mode": changed})
    read = api("GET", legacy + "/mode", session_key=key)
    e2e_recorder.expect(
        "legacy reads change", (read["session_key"], read["mode"]), (key, changed)
    )
    api("PUT", legacy + "/mode", body={"session_key": key, "mode": original})
    e2e_recorder.expect(
        "canonical reads restore",
        api("GET", modern + "/mode", session_key=key)["mode"],
        original,
    )


@e2e_case(
    id="BACKEND-PASSPORT-001",
    suite="backend-bot-identity",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/passport",
        "POST /openapi/v1/bots/{bot_id}/iam-token",
        "POST /openapi/v1/bots/{bot_id}/auth-status",
        "GET /openapi/v1/bots/{bot_id}/auth-status",
    ],
    summary="Verify the issued bot identity survives auth polling through both public spellings and token issuance",
)
def test_issued_identity(bot_path, api, sim_api, e2e_recorder):
    bot = api("GET", bot_path)
    passport = api("GET", bot_path + "/passport")
    e2e_recorder.expect("passport target", passport["bot_id"], bot["bot_id"])
    attributes = {
        k: bot[k]
        for k in ("bot_name", "bot_desc", "engine", "cluster_name", "bot_type")
    }
    for method in ("POST", "GET"):
        options = {"body": attributes} if method == "POST" else attributes
        result = api(method, bot_path + "/auth-status", **options)
        e2e_recorder.expect("issued identity", result["status"], "ISSUED")
    credential = api("POST", bot_path + "/iam-token")
    e2e_recorder.expect(
        "issued credential present", bool(credential["iam_token"]), True
    )
    e2e_recorder.expect(
        "stable passport",
        api("GET", bot_path + "/passport")["passport_id"] == passport["passport_id"],
        True,
    )


@e2e_case(
    id="BACKEND-GRANT-002",
    suite="backend-app-grants",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/authorized-apps",
        "GET /openapi/v1/bots/{bot_id}/authorized-apps",
        "GET /openapi/v1/bots/authorized",
        "DELETE /openapi/v1/bots/{bot_id}/authorized-apps/{app_id}",
    ],
    summary="Delegate one bot to a gateway application, reconcile both grant lists, and revoke it",
)
def test_bot_application_delegation(
    bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    import os

    key = os.environ.get("SIM_TEST_APP_API_KEY")
    if not key:
        reason = "An application credential for the Simulator tenant is required"
        e2e_recorder.mark_blocked(reason)
        raise RuntimeError(reason)
    path = bot_path + "/authorized-apps"
    bot_id = bot_path.rsplit("/", 1)[1]
    headers = {"Authorization": "Bearer " + key}
    grant = binary_api.post(path, headers=headers)
    e2e_recorder.expect("delegation created", grant.status_code, 201)
    app_id = grant.json()["data"]["app_id"]

    def withdraw():
        if app_id in [r["app_id"] for r in api("GET", path)["items"]]:
            api("DELETE", f"{path}/{app_id}")
        api("DELETE", f"{path}/{app_id}", 404)

    resource_registry.register("bot app grant", str(app_id), withdraw)

    def delegated():
        response = binary_api.get("/openapi/v1/bots/authorized", headers=headers)
        e2e_recorder.expect("app listing", response.status_code, 200)
        return [(r["bot_id"], r["owner_id"]) for r in response.json()["data"]["items"]]

    e2e_recorder.expect(
        "owner sees grant",
        [r["app_id"] for r in api("GET", path)["items"] if r["app_id"] == app_id],
        [app_id],
    )
    e2e_recorder.expect("app sees bot", (bot_id, sim_api.staff_id) in delegated(), True)
    withdraw()
    e2e_recorder.expect(
        "delegated bot removed", (bot_id, sim_api.staff_id) in delegated(), False
    )
