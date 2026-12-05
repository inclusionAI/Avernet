from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ORG-001",
    suite="backend-organization-directory",
    layer="service-api",
    state="draft",
    covers=["GET /openapi/v1/org/user", "GET /openapi/v1/org/dept"],
    summary="Resolve a missing staff identifier and reconcile its absent department against directory search",
)
def test_missing_staff(signed_api, e2e_recorder):
    call, owner = signed_api
    missing = "missing-" + owner
    person = call("GET", "/openapi/v1/org/user", query={"user_id": missing})
    e2e_recorder.expect(
        "directory target",
        (person["user_id"], person["dept_no"], person["dept_path"]),
        (missing, None, None),
    )
    e2e_recorder.expect(
        "no department match",
        call("GET", "/openapi/v1/org/dept", query={"keyword": missing}),
        [],
    )


@e2e_case(
    id="BACKEND-CATALOG-001",
    suite="backend-public-bot-catalog",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/catalog/search",
        "GET /openapi/v1/bots/catalog/discover",
        "GET /openapi/v1/bots/catalog/profile/{bot_uuid}",
    ],
    summary="Resolve a discoverable baseline bot through keyword search, discovery and public profile",
)
def test_public_profile(api, sim_api, baseline, e2e_recorder):
    from urllib.parse import quote

    name = baseline("SIM_PUBLIC_BOT_NAME")
    catalog = "/openapi/v1/bots/catalog"
    search = api("GET", catalog + "/search", search=name)["items"]
    target = next(r for r in search if r["name"] == name and r["bot_uuid"])
    found = api("GET", catalog + "/discover", keyword=name)["items"]
    e2e_recorder.expect(
        "same public identity",
        target["bot_uuid"] in [r["bot_uuid"] for r in found],
        True,
    )
    profile = api("GET", catalog + "/profile/" + quote(target["bot_uuid"], safe=""))
    e2e_recorder.expect(
        "matching profile",
        (profile["bot_id"], profile["bot_name"]),
        (target["bot_id"], name),
    )


@e2e_case(
    id="BACKEND-ORG-002",
    suite="backend-organization-directory",
    layer="service-api",
    state="ready",
    covers=["GET /openapi/v1/org/user"],
    summary="Directory identity lookup requires a principal even when a target user is supplied",
)
def test_directory_principal_required(backend_client, signed_api, e2e_recorder):
    call, owner = signed_api
    path = "/openapi/v1/org/user"
    query = {"user_id": "directory-" + owner}
    denied = backend_client.get(path, params=query)
    envelope = denied.json()
    e2e_recorder.expect(
        "unsigned identity lookup returns no directory payload",
        (denied.status_code, envelope["code"], envelope["message"], envelope["data"]),
        (401, 401000, "Unauthorized", None),
    )
    user = call("GET", path, query=query)
    e2e_recorder.expect(
        "signed identity lookup returns the requested identity",
        (user["user_id"], user["dept_no"], user["dept_path"]),
        (query["user_id"], None, None),
    )
