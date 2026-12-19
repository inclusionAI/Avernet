from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-MARKET-CLI-001",
    suite="backend-market-cli",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/market/clis/availability",
        "GET /openapi/v1/bots/market/clis/{cli_code}",
    ],
    summary="A signed caller can read market availability and receives a public 404 for an absent package",
)
def test_missing_market_cli(signed_api, e2e_recorder):
    call, _ = signed_api
    collection = "/openapi/v1/bots/market/clis"
    code = "missing-" + e2e_recorder.case_run_id.lower()

    e2e_recorder.expect(
        "market visible for signed caller",
        call("GET", collection + "/availability", include_user_id=False)["visible"],
        True,
    )
    response = call("GET", f"{collection}/{code}", 404, include_user_id=False, raw=True)
    error = response.json()
    e2e_recorder.expect(
        "absent package envelope",
        (error["code"], error["message"], error["data"]),
        (404000, "Not found", None),
    )


@e2e_case(
    id="BACKEND-MARKET-CLI-002",
    suite="backend-market-cli",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/clis/{cli_code}",
        "POST /openapi/v1/bots/{bot_id}/clis/{cli_code}/retry",
    ],
    summary="Round-trip an active SkillSet's CLI membership and reject retry without a failed delivery",
)
def test_cli_membership_and_retry(bot_path, api, sim_api, track, e2e_recorder):
    skill_sets = bot_path + "/skill-sets"
    skill_set = api(
        "POST", skill_sets, 201, body={"name": "market-cli-" + sim_api.run_id}
    )
    path = f"{skill_sets}/{skill_set['id']}"

    def deactivate_before_delete():
        if api("GET", path)["is_active"]:
            api("POST", path + "/deactivate")
        e2e_recorder.expect(
            "cleanup SkillSet is inactive", api("GET", path)["is_active"], False
        )

    track("skill-set", path, before_delete=deactivate_before_delete)
    e2e_recorder.expect(
        "new SkillSet is active by default", skill_set["is_active"] is True, True
    )

    cli_code = "example-" + sim_api.run_id.lower()
    members = path + "/clis"
    member = f"{members}/{cli_code}"
    e2e_recorder.expect("initial members", api("GET", members), [])
    e2e_recorder.expect("membership added", api("PUT", member)["changed"], True)
    e2e_recorder.expect(
        "persisted package",
        [item["cli_code"] for item in api("GET", members)],
        [cli_code],
    )
    e2e_recorder.expect(
        "duplicate add is a no-op", api("PUT", member)["changed"], False
    )

    status, error = sim_api.request(
        "POST",
        f"{bot_path}/clis/{cli_code}/retry",
        query={"user_id": sim_api.staff_id},
    )
    e2e_recorder.expect("retry rejected", (status, error["code"]), (409, 409212))

    e2e_recorder.expect("membership removed", api("DELETE", member)["changed"], True)
    e2e_recorder.expect("no remaining members", api("GET", members), [])
