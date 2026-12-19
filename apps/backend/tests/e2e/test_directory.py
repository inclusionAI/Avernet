from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-ORG-001",
    suite="backend-organization-directory",
    layer="service-api",
    state="ready",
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
    state="ready",
    covers=[
        "GET /openapi/v1/bots/catalog/search",
        "GET /openapi/v1/bots/catalog/discover",
        "GET /openapi/v1/bots/catalog/profile/{bot_uuid}",
    ],
    summary="Create a disposable public Bot and reconcile its search, discovery and profile from another user",
)
def test_public_profile(sim_api, baseline, resource_registry, e2e_recorder):
    import os
    from urllib.parse import quote

    import httpx

    bcs_url = baseline("SIM_BCS_URL")
    provider = baseline("SIM_BCS_PROVIDER_ID")
    provider_admin = baseline("SIM_BCS_PROVIDER_ADMIN_TOKEN")
    reader = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    assert reader.staff_id != sim_api.staff_id
    name = "catalog-" + sim_api.run_id
    catalog = "/openapi/v1/bots/catalog"

    def read(path, expected=200, **query):
        status, response = reader.request(
            "GET", catalog + path, query={"user_id": reader.staff_id, **query}
        )
        assert status == expected, (
            f"GET {catalog + path}: expected {expected}, got {status}"
        )
        return response.get("data")

    status, response = sim_api.request(
        "POST",
        "/openapi/v1/bots",
        query={"user_id": sim_api.staff_id},
        body={
            "bot_name": name,
            "bot_desc": "Disposable local public catalog fixture",
            "engine": "openclaw",
            "cluster_name": "ACRA",
            "bot_type": "personal",
        },
    )
    data = response.get("data") or {}
    bot = data.get("bot_id")
    address = quote(f"{bot}:{sim_api.staff_id}", safe="")
    profile_path = "/profile/" + address

    def cleanup():
        sim_api.delete_bot_and_verify(bot)
        read(profile_path, 404)
        assert read("/search", search=name, visibility="public")["total"] == 0

    if bot and (status == 201 or status == 500 and data.get("retryable")):
        resource_registry.register("bot", bot, cleanup)
    e2e_recorder.expect("catalog Bot created", (status, bool(bot)), (201, True))
    with httpx.Client(base_url=bcs_url, timeout=15, trust_env=False) as bcs:
        visibility = bcs.patch(
            f"/providers/{quote(provider, safe='')}/bots/{address}/attributes",
            headers={"Authorization": f"Bearer {provider_admin}"},
            json={"visibility": "public", "user_visibility": "public"},
        )
        assert visibility.status_code == 200, "Fixture Bot visibility update failed"

    def indexed():
        search = read("/search", search=name, visibility="public")["items"]
        matches = [
            row for row in search if row["name"] == name and row["bot_id"] == bot
        ]
        return bool(matches), matches

    matches = sim_api.wait_until(indexed, timeout=45, desc="public catalog search")
    e2e_recorder.expect("one public fixture", len(matches), 1)
    (target,) = matches
    e2e_recorder.expect("public visibility", target["visibility"], "public")
    e2e_recorder.expect(
        "public Bot address", target["bot_uuid"], f"{bot}:{sim_api.staff_id}"
    )

    # Standalone Simulators can have a separate recommendation index with
    # no background catalog synchronization. Only own this new Bot's worker.
    if fuse_url := os.environ.get("SIM_BCSFUSE_URL"):
        worker = f"{fuse_url.rstrip('/')}/v1/workers/{address}"

        def remove_worker():
            with httpx.Client(timeout=15, trust_env=False) as client:
                assert client.delete(worker).status_code in (200, 404)
                assert client.get(worker).status_code == 404

        with httpx.Client(timeout=15, trust_env=False) as client:
            existing = client.get(worker)
            assert existing.status_code in (200, 404)
            if existing.status_code == 404:
                resource_registry.register("catalog worker", address, remove_worker)
                synced = client.post(
                    worker + "/sync",
                    json={
                        "name": name,
                        "description": "Disposable local public catalog fixture",
                        "availability": "public",
                        "runtime_state": "online",
                        "profile": {"display_name": name},
                    },
                )
                assert synced.status_code == 200
                assert synced.json()["worker_id"] == target["bot_uuid"]

    def recommended():
        rows = read("/discover", keyword=name)["items"]
        ids = [row["bot_uuid"] for row in rows]
        return target["bot_uuid"] in ids, ids

    found = sim_api.wait_until(
        recommended, timeout=90, desc="public catalog recommendation"
    )
    e2e_recorder.expect("same public identity", target["bot_uuid"] in found, True)
    profile = read(profile_path)
    e2e_recorder.expect(
        "matching profile",
        (profile["bot_id"], profile["bot_uuid"], profile["bot_name"]),
        (target["bot_id"], target["bot_uuid"], name),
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
