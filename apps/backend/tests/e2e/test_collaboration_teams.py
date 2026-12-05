from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-TEAM-001",
    suite="backend-bot-team-revisions",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/collaboration/tasks/bot-teams",
        "POST /openapi/v1/collaboration/tasks/bot-teams",
        "GET /openapi/v1/collaboration/tasks/bot-teams/{bot_team_id}",
        "PUT /openapi/v1/collaboration/tasks/bot-teams/{bot_team_id}",
        "POST /openapi/v1/collaboration/tasks/bot-teams/{bot_team_id}/archive",
    ],
    summary="Preserve a published team revision when a nonmember tries to create, edit or archive it",
)
def test_team_member_boundary(
    api, sim_api, simulator_space, resource_registry, listed_item, e2e_recorder
):
    root = "/openapi/v1/collaboration/tasks/bot-teams"
    space_id, _ = simulator_space
    status, _, bot_id = sim_api.create_bot_with_manifest(
        name_prefix="team", space_id=str(space_id)
    )
    e2e_recorder.expect("team bot accepted", status, 202)
    e2e_recorder.expect("team bot ready", sim_api.wait_bot_terminal(bot_id), "READY")
    created = api(
        "POST", root, 201,
        body={
            "space_id": space_id,
            "name": "Team " + sim_api.run_id,
            "description": "A disposable team for the authorization journey",
            "nodes": [{"code": "review", "name": "Review", "bot_ids": [bot_id]}],
        },
    )
    team_id = created["bot_team"]["bot_team_id"]
    path = root + "/" + team_id

    def track_team(created_team_id):
        team_path = root + "/" + created_team_id

        def archive():
            api("POST", team_path + "/archive")
            assert api("GET", team_path)["bot_team"]["status"] == "archived"
            teams = api("GET", root, space_id=space_id, status="active")["items"]
            assert created_team_id not in [team["bot_team_id"] for team in teams]

        resource_registry.register("Bot team (archive)", created_team_id, archive)

    track_team(team_id)
    outsider = sim_api.clone_as(staff_id="003" if sim_api.staff_id == "002" else "002")
    detail = api("GET", path)
    team = detail["bot_team"]
    version = next(
        r
        for r in detail["revisions"]
        if r["bot_team_revision_id"] == team["published_revision_id"]
    )
    listing = listed_item(root, "bot_team_id", team_id, space_id=team["space_id"])
    e2e_recorder.expect(
        "listed published revision",
        listing["published_revision_id"],
        version["bot_team_revision_id"],
    )
    denied, _ = outsider.request("GET", path, query={"user_id": outsider.staff_id})
    e2e_recorder.expect("nonmember cannot read team", denied, 403)
    update = {
        "name": team["name"],
        "description": "Nonmember change",
        "nodes": version["nodes"],
    }
    for method, url, body in (
        ("POST", root, {**update, "space_id": team["space_id"]}),
        ("PUT", path, update),
        ("POST", path + "/archive", None),
    ):
        status, result = outsider.request(
            method, url, query={"user_id": outsider.staff_id}, body=body
        )
        if method == "POST" and url == root and status == 201:
            track_team(result["data"]["bot_team"]["bot_team_id"])
        e2e_recorder.expect("nonmember refused " + method + url, status, 403)
    e2e_recorder.expect("no unauthorized revision", api("GET", path) == detail, True)
