"""Deliver a governed Repo Skill through an ordinary active SkillSet."""

import json

import pytest
from avernet_e2e.golden import message_runtime
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-SKILL-CENTER-001",
    suite="backend-skill-center-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/skills/repository",
        "GET /openapi/v1/bots/skills/repository/{skill_id}",
        "GET /openapi/v1/bots/skills/{skill_id}/readme",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/activate",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
    ],
    summary="Discover a governed Repo Skill, deliver its exact SKILL.md through an active SkillSet, and release the final owner",
)
def test_catalog_skill_delivery(
    governed_catalog, golden_bot_path, api, sim_api, resource_registry, e2e_recorder
):
    bot = golden_bot_path
    catalog = "/openapi/v1/bots/skills/repository"
    # Repository discovery is read-only: never seed or synchronize a shared catalog.
    page = 1
    skill = None
    while skill is None:
        result = api("GET", catalog, page=page, page_size=100)
        for item in result["items"]:
            sid = str(item["id"])
            current = api("GET", bot + "/skills/" + sid)
            if not current["active"]:
                skill = api("GET", catalog + "/" + sid)
                break
        if skill is not None or page * 100 >= result["total"]:
            break
        page += 1
    if skill is None:
        e2e_recorder.mark_blocked("No unowned governed Repo Skill catalog seed")
        pytest.skip("A governed Repo Skill outside the Bot defaults is required")
    sid = str(skill["id"])
    assert skill["git_path"].startswith("git://")
    document = api("GET", "/openapi/v1/bots/skills/" + sid + "/readme")["content"]
    assert document.strip(), "Catalog SKILL.md must be nonempty"

    item = api(
        "POST",
        bot + "/skill-sets",
        201,
        body={"name": "repo-golden-" + sim_api.run_id},
    )
    path = bot + "/skill-sets/" + item["id"]

    def remove_set():
        if api("GET", path)["is_active"]:
            api("POST", path + "/deactivate")
        api("DELETE", path)
        api("GET", path, 404)

    resource_registry.register("catalog SkillSet", item["id"], remove_set)
    members = path + "/skills"
    binding = members + "/" + sid

    def unbind():
        if any(row["skill_id"] == sid for row in api("GET", members)):
            api("DELETE", binding)
        assert all(row["skill_id"] != sid for row in api("GET", members))
        sim_api.wait_until(
            lambda: (not api("GET", bot + "/skills/" + sid)["active"], None),
            timeout=120,
            desc="Repo Skill owner release",
        )

    api("PUT", binding)
    resource_registry.register("catalog Skill binding", sid, unbind)
    api("POST", path + "/activate")
    e2e_recorder.expect(
        "active SkillSet persisted", api("GET", path)["is_active"], True
    )
    e2e_recorder.expect(
        "catalog identity persisted",
        [row["skill_id"] for row in api("GET", members)],
        [sid],
    )
    sim_api.wait_until(
        lambda: (api("GET", bot + "/skills/" + sid)["active"], None),
        timeout=120,
        desc="Repo Skill desired activation",
    )
    receipt = "repo-skill-" + sim_api.run_id + ".md"
    resources = bot + "/resources"

    def remove_receipt():
        status, _ = sim_api.request(
            "DELETE",
            resources,
            query={"user_id": sim_api.staff_id, "path": receipt},
        )
        assert status in (200, 404)
        api("GET", resources + "/stat", 404, path=receipt)

    with message_runtime(sim_api, bot, resource_registry, e2e_recorder) as runtime:
        resource_registry.register("device Skill receipt", receipt, remove_receipt)
        # The expected contents are deliberately absent from the prompt.
        runtime[0](
            "Use real filesystem tools to locate the currently active Skill named "
            + json.dumps(skill["name"])
            + ". Read its active SKILL.md and use a shell to copy its exact bytes "
            "to workspace file "
            + json.dumps(receipt)
            + ". Resolve the active directory from your runtime configuration; "
            "do not use a catalog/content-store copy or synthesize the document."
        )
        e2e_recorder.expect(
            "device SKILL.md matches catalog bytes",
            api("GET", resources + "/preview", path=receipt)["content"],
            document,
        )
        unbind()
        e2e_recorder.expect("membership removed", api("GET", members), [])
        # active is stored desired ownership, not a claim of physical file deletion.
        e2e_recorder.expect(
            "no remaining Skill owner",
            api("GET", bot + "/skills/" + sid)["active"],
            False,
        )
