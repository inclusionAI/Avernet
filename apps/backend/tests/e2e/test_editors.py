import os

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-EDITOR-001",
    layer="simulator",
    suite="backend-editors",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/space",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "POST /openapi/v1/bots/{bot_id}/editors",
        "GET /openapi/v1/bots/{bot_id}/editors",
        "GET /openapi/v1/bots/{bot_id}/edit-lock",
        "POST /openapi/v1/bots/{bot_id}/edit-lock",
        "POST /openapi/v1/bots/{bot_id}/edit-lock/steal",
        "DELETE /openapi/v1/bots/{bot_id}/edit-lock",
        "PATCH /openapi/v1/bots/{bot_id}/editors/{editor_id}",
        "DELETE /openapi/v1/bots/{bot_id}/editors/{editor_id}",
    ],
    summary="Grant editor standing, change its role, and restore the team member’s read-only standing",
)
def test_editor_grant_and_revocation(
    track, api, sim_api, resource_registry, e2e_recorder
):
    other = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))
    base = "/openapi/v1/bots/spaces"
    space = api(
        "POST",
        base + "/create",
        201,
        body={"space_name": "Editors-" + sim_api.run_id, "skipSC": True},
    )
    space_path = f"{base}/{space['space_id']}"
    track("space", space_path, read_path=space_path + "/members")
    api("POST", space_path + "/members", 201, body={"member_user_id": other.staff_id})
    status, _, bot_id = sim_api.create_bot_with_manifest(name_prefix="editors")
    e2e_recorder.expect("manifest accepted", status, 202)
    e2e_recorder.expect("bot provisioned", sim_api.wait_bot_terminal(bot_id), "READY")
    bot_path = "/openapi/v1/bots/" + bot_id
    api("PUT", bot_path + "/space", body={"space_id": str(space["space_id"])})

    def attempt_edit():
        return other.request(
            "POST",
            bot_path + "/skill-sets",
            query={"user_id": other.staff_id, "owner_id": sim_api.staff_id},
            body={"name": "Standing probe"},
        )

    status, _ = attempt_edit()
    e2e_recorder.expect("inherited membership cannot edit", status, 404)
    editors = bot_path + "/editors"
    row = api(
        "POST", editors, 201, body={"editor_user_id": other.staff_id, "role": "member"}
    )
    path = f"{editors}/{row['id']}"

    def revoke():
        if any(item["id"] == row["id"] for item in api("GET", editors)["items"]):
            api("DELETE", path)
        assert row["id"] not in [item["id"] for item in api("GET", editors)["items"]]

    resource_registry.register("editor", str(row["id"]), revoke)
    api("PATCH", path, body={"role": "admin"})
    roles = [
        item["role"]
        for item in api("GET", editors)["items"]
        if item["user_id"] == other.staff_id
    ]
    e2e_recorder.expect("promoted editor", roles, ["admin"])
    status, _ = attempt_edit()
    e2e_recorder.expect("explicit editor reaches owner-held lock", status, 423)
    status, detail = other.get_bot(bot_id, owner_id=sim_api.staff_id)
    e2e_recorder.expect("editor admitted", status, 200)
    e2e_recorder.expect("shared private bot", detail["data"]["bot_id"], bot_id)
    lock_path = bot_path + "/edit-lock"
    query = {"user_id": other.staff_id, "owner_id": sim_api.staff_id}
    status, stolen = other.request("POST", lock_path + "/steal", query=query)
    e2e_recorder.expect("personal editor can steal", (status, stolen["data"]["acquired"]), (200, True))
    lock = api("GET", lock_path)
    e2e_recorder.expect("owner sees editor lock", lock["holder_user_id"], other.staff_id)
    e2e_recorder.expect("owner retains standing", lock["can_edit"], True)
    api("POST", lock_path + "/steal")
    status, _ = attempt_edit()
    e2e_recorder.expect("old editor cannot save after steal", status, 423)
    api("DELETE", lock_path)
    status, _ = attempt_edit()
    e2e_recorder.expect("released lock still requires acquisition", status, 423)
    status, acquired = other.request("POST", lock_path, query=query)
    e2e_recorder.expect("editor acquires free lock", (status, acquired["data"]["acquired"]), (200, True))
    status, released = other.request("DELETE", lock_path, query=query)
    e2e_recorder.expect("editor releases own lock", (status, released["data"]["released"]), (200, True))
    revoke()
    status, _ = other.request("POST", lock_path + "/steal", query=query)
    e2e_recorder.expect("revoked editor cannot steal", status, 404)
    status, denied = attempt_edit()
    e2e_recorder.expect("revoked standing", status, 404)
    e2e_recorder.expect("no private detail", denied.get("data"), None)
