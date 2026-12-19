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
    state="ready",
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
    state="ready",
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


@e2e_case(
    id="BACKEND-SKILLS-003",
    suite="backend-skill-set-membership",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/activate",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/resources",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcp-permissions",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcp-permission-requests",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references",
    ],
    summary="Activate an empty skill set and reconcile its zero capability and permission projections",
)
def test_empty_set_permissions(skill_set, api, sim_api, e2e_recorder):
    collection, path, _ = skill_set
    api("POST", path + "/deactivate")
    api("POST", path + "/activate")
    for suffix in ("skills", "mcps", "mcp-permissions"):
        e2e_recorder.expect("empty " + suffix, api("GET", path + "/" + suffix), [])
    e2e_recorder.expect(
        "no applications",
        api("POST", path + "/mcp-permission-requests", body={"reason": "Empty set"}),
        [],
    )
    e2e_recorder.expect(
        "no references", api("GET", path + "/skill-center-references")["items"], []
    )
    rows = api("GET", collection + "/resources")
    projection = next(r for r in rows if r["id"] == path.rsplit("/", 1)[1])
    e2e_recorder.expect(
        "active empty set",
        (projection["is_active"], projection["mcps"], projection["clis"]),
        (True, [], []),
    )


@e2e_case(
    id="BACKEND-SKILLS-004",
    suite="backend-local-skill-distribution",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/skills/upload",
        "POST /openapi/v1/bots/{bot_id}/skills",
        "POST /openapi/v1/bots/{bot_id}/skills/upload-folder",
        "GET /openapi/v1/bots/skills",
        "GET /openapi/v1/bots/{bot_id}/skills",
        "GET /openapi/v1/bots/skills/{skill_id}",
        "DELETE /openapi/v1/bots/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/skills/{skill_id}/activate",
        "POST /openapi/v1/bots/skills/{skill_id}/deactivate",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/activate",
        "POST /openapi/v1/bots/{bot_id}/skills/{skill_id}/deactivate",
        "GET /openapi/v1/bots/skills/{skill_id}/readme",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}/content",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}/parameters",
        "PUT /openapi/v1/bots/{bot_id}/skills/{skill_id}/parameters",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}/security-observations",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
    ],
    summary="Replace the package across upload formats, configure the local skill and reconcile set membership and activation",
)
def test_local_skill_package(
    skill_set, bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    import io
    import zipfile

    modern = bot_path + "/skills"
    legacy = "/openapi/v1/bots/skills"
    locator = {"bot_id": bot_path.rsplit("/", 1)[1]}
    name = "notes-" + sim_api.run_id.lower()

    def document(note):
        return (
            f"---\nname: {name}\ndescription: Summarize notes\n"
            "config:\n  - name: format\n    required: true\n"
            f"---\n{note}\n"
        )

    def archive(note):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as package:
            package.writestr("SKILL.md", document(note))
        return buffer.getvalue()

    headers = {"Content-Type": "application/zip"}
    response = binary_api.post(modern, content=archive("Original"), headers=headers)
    e2e_recorder.expect("created skill", response.status_code, 201)
    sid = response.json()["data"]["skill"]["skill_id"]
    path = modern + "/" + sid
    old = legacy + "/" + sid

    binding = skill_set[1] + "/skills/" + sid

    def remove():
        members = api("GET", skill_set[1] + "/skills")
        if any(row["skill_id"] == sid for row in members):
            api("DELETE", binding)
        if api("GET", path)["active"]:
            api("POST", path + "/deactivate")
        api("DELETE", old, **locator)
        api("GET", path, 404)

    resource_registry.register("local skill", sid, remove)
    response = binary_api.post(
        legacy + "/upload", params=locator, content=archive("Revised"), headers=headers
    )
    e2e_recorder.expect(
        "same-name update",
        (response.status_code, response.json()["data"]["skill"]["skill_id"]),
        (200, sid),
    )
    text = document("Final instructions")
    folder = binary_api.post(
        modern + "/upload-folder",
        files={"files": ("SKILL.md", text, "text/markdown")},
        data={"file_paths": '["SKILL.md"]'},
    )
    e2e_recorder.expect(
        "folder replaces package",
        (folder.status_code, folder.json()["data"]["operation"]),
        (200, "updated"),
    )
    for root, query in ((modern, {}), (legacy, locator)):
        rows = api("GET", root, **query)["items"]
        e2e_recorder.expect(
            "one local skill", [r["skill_id"] for r in rows if r["name"] == name], [sid]
        )
    for read in (path + "/content", old + "/readme"):
        e2e_recorder.expect("replacement contents", api("GET", read)["content"], text)
    api("PUT", path + "/parameters", body={"parameters": {"format": "short"}})
    e2e_recorder.expect(
        "parameters saved",
        api("GET", path + "/parameters")["parameters"],
        {"format": "short"},
    )
    observations = api("GET", path + "/security-observations")
    if observations["current"]:
        e2e_recorder.expect(
            "current scan listed",
            observations["current"]["observation_id"]
            in [r["observation_id"] for r in observations["history"]["items"]],
            True,
        )
    else:
        e2e_recorder.expect(
            "no stale current verdict",
            observations["current_status"] in ("UNKNOWN", "OBSERVATION_FAILED"),
            True,
        )
    api("PUT", binding)
    e2e_recorder.expect(
        "repeat binding idempotent", api("PUT", binding)["changed"], False
    )
    api("DELETE", binding)
    e2e_recorder.expect(
        "unbound",
        sid in [r["skill_id"] for r in api("GET", skill_set[1] + "/skills")],
        False,
    )
    for writer, reader, query in ((old, path, locator), (path, old, {})):
        api("POST", writer + "/activate", **query)
        e2e_recorder.expect(
            "activation visible", api("GET", reader, **locator)["active"], True
        )
        api("DELETE", path, 409)
        api("POST", writer + "/deactivate", **query)
        e2e_recorder.expect(
            "deactivation visible", api("GET", reader, **locator)["active"], False
        )


@e2e_case(
    id="BACKEND-SKILLS-005",
    suite="backend-skill-set-mcp",
    layer="simulator",
    state="ready",
    covers=[
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps/{server_code}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcps",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/mcp-permissions",
    ],
    summary="Add and remove an explicit server and reconcile its permission row with membership",
)
def test_mcp_membership(skill_set, api, baseline, sim_api, e2e_recorder):
    _, path, _ = skill_set
    code = baseline("SIM_TEST_MCP_CODE", default="simulator.mcp.allowed")
    members = path + "/mcps"
    api("PUT", members + "/" + code)
    e2e_recorder.expect(
        "explicit membership", [r["server_code"] for r in api("GET", members)], [code]
    )
    e2e_recorder.expect(
        "permitted member",
        [
            (r["server_code"], r["has_permission"])
            for r in api("GET", path + "/mcp-permissions")
        ],
        [(code, True)],
    )
    api("DELETE", members + "/" + code)
    e2e_recorder.expect("membership removed", api("GET", members), [])
    e2e_recorder.expect(
        "permission row removed", api("GET", path + "/mcp-permissions"), []
    )


@e2e_case(
    id="BACKEND-SKILLS-006",
    suite="backend-skill-center-reference-admission",
    layer="simulator",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skill-center-references/{reference_id}",
    ],
    summary="Reject an oversized reference batch atomically and verify its set has no pending or added skills",
)
def test_reference_batch_limit(skill_set, binary_api, api, sim_api, e2e_recorder):
    _, path, _ = skill_set
    references = path + "/skill-center-references"
    codes = [f"sample-{i}" for i in range(21)]
    response = binary_api.post(
        references,
        json={"skill_codes": codes},
        headers={"Idempotency-Key": sim_api.run_id},
    )
    e2e_recorder.expect("oversized batch rejected", response.status_code, 422)
    api("GET", references + "/" + sim_api.run_id, 404)
    e2e_recorder.expect("no partial references", api("GET", references)["total"], 0)
    e2e_recorder.expect("no partial membership", api("GET", path + "/skills"), [])
