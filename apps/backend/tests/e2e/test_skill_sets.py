import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def skill_set(bot_path, api, sim_api, track):
    collection = bot_path + "/skill-sets"
    name = "skills-" + sim_api.run_id
    item = api("POST", collection, 201, body={"name": name})
    path = collection + "/" + item["id"]

    def deactivate():
        if api("GET", path)["is_active"]:
            api("POST", path + "/deactivate")

    track("skill-set", path, before_delete=deactivate)
    return collection, path, name


@e2e_case(
    id="BACKEND-SKILLS-001",
    layer="simulator",
    suite="backend-skill-sets",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
    ],
    summary="Reject a duplicate skill set name and persist the surviving set's rename",
)
def test_duplicate_and_rename(skill_set, api, sim_api, e2e_recorder):
    collection, path, name = skill_set
    api("POST", collection, 409, body={"name": name})
    matches = [row["id"] for row in api("GET", collection) if row["name"] == name]
    e2e_recorder.expect("single set", matches, [path.rsplit("/", 1)[1]])
    api("PUT", path, body={"name": name + "-renamed"})
    e2e_recorder.expect("persisted rename", api("GET", path)["name"], name + "-renamed")


@e2e_case(
    id="BACKEND-SKILLS-002",
    layer="simulator",
    suite="backend-skill-sets",
    state="draft",
    covers=[
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
    ],
    summary="Protect active skill sets from deletion until deactivation",
)
def test_active_deletion_guard(skill_set, api, sim_api, e2e_recorder):
    _, path, _ = skill_set
    api("DELETE", path, 409)
    e2e_recorder.expect("still active", api("GET", path)["is_active"], True)
    api("POST", path + "/deactivate")
    e2e_recorder.expect("deactivated", api("GET", path)["is_active"], False)
