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
def test_team_member_boundary(api, sim_api, baseline, listed_item, e2e_recorder):
    root = "/openapi/v1/collaboration/tasks/bot-teams"
    team_id = baseline("SIM_COLLAB_TEAM_ID")
    outsider = sim_api.clone_as(staff_id=baseline("SIM_COLLAB_NONMEMBER_ID"))
    path = root + "/" + team_id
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
        status, _ = outsider.request(
            method, url, query={"user_id": outsider.staff_id}, body=body
        )
        e2e_recorder.expect("nonmember refused " + method + url, status, 403)
    e2e_recorder.expect("no unauthorized revision", api("GET", path) == detail, True)
