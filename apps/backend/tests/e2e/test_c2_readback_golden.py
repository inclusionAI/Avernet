"""Observe C2 admission on the real engine and device, independently of writes."""

import io
import zipfile

from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-C2-READBACK-001",
    suite="backend-c2-readback-golden",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots",
        "POST /openapi/v1/bots/with-manifest",
        "GET /openapi/v1/bots/{bot_id}/with-manifest/status",
        "GET /openapi/v1/bots/{bot_id}",
        "DELETE /openapi/v1/bots/{bot_id}",
        "GET /openapi/v1/bots/{bot_id}/engine/status",
        "GET /openapi/v1/bots/{bot_id}/engine-version",
        "POST /openapi/v1/bots/{bot_id}/skills",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}/content",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/resources/upload",
        "GET /openapi/v1/bots/{bot_id}/resources/download",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
    ],
    summary="Read accepted Bot runtime, active local Skill bytes and uploaded file bytes from the device, then verify deletion",
)
def test_c2_downstream_readback(
    golden_bot_path, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    bot = golden_bot_path
    bot_id = bot.rsplit("/", 1)[1]
    detail = api("GET", bot)
    e2e_recorder.expect(
        "R2C2 accepted Bot identity",
        (
            detail["bot_id"],
            detail["owner_entity_id"],
            detail["engine"],
            detail["status"],
        ),
        (bot_id, sim_api.staff_id, "openclaw", "ACTIVE"),
    )

    def running():
        status, envelope = sim_api.request(
            "GET", bot + "/engine/status", query={"user_id": sim_api.staff_id}
        )
        if status in (502, 503, 504):
            return False, status
        assert status == 200, f"engine status HTTP {status}"
        data = envelope["data"]
        return data["running"], data["engine"]

    e2e_recorder.expect(
        "R2C2 downstream engine running",
        sim_api.wait_until(running, desc="C2 engine running"),
        "openclaw",
    )
    version = api("GET", bot + "/engine-version")
    e2e_recorder.expect(
        "R2C2 observed runtime scope",
        (version["context"]["bot_id"], version["context"]["stage"]),
        (bot_id, "draft"),
    )
    # A context echoed with read_failed is not a successful runtime read.
    e2e_recorder.expect(
        "R2C2 runtime release read succeeded",
        version["detection"]["status"] in ("known", "legacy"),
        True,
    )
    e2e_recorder.expect(
        "R2C2 runtime instance selected", bool(version["context"]["instance_id"]), True
    )

    name = "c2-" + sim_api.run_id.lower()
    document = (
        f"---\nname: {name}\ndescription: C2 device readback\n---\n"
        f"Exact device receipt: {sim_api.run_id}\n"
    ).encode()
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("SKILL.md", document)
    uploaded = binary_api.post(
        bot + "/skills",
        content=package.getvalue(),
        headers={"Content-Type": "application/zip"},
    )
    assert uploaded.status_code == 201, f"Skill upload HTTP {uploaded.status_code}"
    sid = uploaded.json()["data"]["skill"]["skill_id"]
    skill = bot + "/skills/" + sid

    def remove_skill():
        api("DELETE", skill)
        api("GET", skill, 404)
        api("GET", skill + "/content", 404)

    resource_registry.register("C2 local Skill", sid, remove_skill)
    stored = api("GET", skill)
    e2e_recorder.expect(
        "R5C2 persisted local Skill", (stored["skill_id"], stored["name"]), (sid, name)
    )
    e2e_recorder.expect(
        "R5C2 device package content",
        api("GET", skill + "/content")["content"].encode() == document,
        True,
    )
    resources = bot + "/resources"
    # OpenClaw's workspace-relative active entry; never read the corpus as
    # evidence of activation. Engine owns the physical layout and symlink.
    active_document = "skills/" + name + "/SKILL.md"
    e2e_recorder.expect(
        "R5C2 uninstalled Skill has no active device entry",
        binary_api.get(
            resources + "/download", params={"path": active_document}
        ).status_code,
        404,
    )
    created = api("POST", bot + "/skill-sets", 201, body={"name": name})
    skill_set = bot + "/skill-sets/" + created["id"]
    binding = skill_set + "/skills/" + sid

    def remove_set():
        members = api("GET", skill_set + "/skills")
        if any(row["skill_id"] == sid for row in members):
            api("DELETE", binding)
        assert all(row["skill_id"] != sid for row in api("GET", skill_set + "/skills"))
        if api("GET", skill_set)["is_active"]:
            api("POST", skill_set + "/deactivate")
        api("DELETE", skill_set)
        api("GET", skill_set, 404)

    resource_registry.register("C2 SkillSet", created["id"], remove_set)
    e2e_recorder.expect(
        "R5C2 active SkillSet", api("GET", skill_set)["is_active"], True
    )
    api("PUT", binding)
    e2e_recorder.expect(
        "R5C2 accepted membership",
        [row["skill_id"] for row in api("GET", skill_set + "/skills")],
        [sid],
    )
    e2e_recorder.expect("R5C2 desired activation", api("GET", skill)["active"], True)

    def projected():
        response = binary_api.get(
            resources + "/download", params={"path": active_document}
        )
        if response.status_code in (404, 502, 503, 504):
            return False, response.status_code
        assert response.status_code == 200, (
            f"Skill projection HTTP {response.status_code}"
        )
        return response.content == document, response.content == document

    e2e_recorder.expect(
        "R5C2 active device projection bytes",
        sim_api.wait_until(projected, desc="C2 active Skill bytes"),
        True,
    )

    # The upload contract allowlists extensions; preserve binary bytes in .txt.
    filename = name + ".txt"
    content = b"\x00C2 device bytes\xff\r\n" + sim_api.run_id.encode()

    def remove_file():
        response = binary_api.delete(resources, params={"path": filename})
        assert response.status_code in (200, 404), (
            f"file deletion HTTP {response.status_code}"
        )
        api("GET", resources + "/stat", 404, path=filename)
        assert (
            binary_api.get(
                resources + "/download", params={"path": filename}
            ).status_code
            == 404
        )

    # Register before the write so a partial upload is also cleaned up.
    resource_registry.register("C2 workspace file", filename, remove_file)
    response = binary_api.post(
        resources + "/upload",
        params={"path": filename},
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    e2e_recorder.expect("R8C2 upload accepted", response.status_code, 201)
    e2e_recorder.expect(
        "R8C2 device file size",
        api("GET", resources + "/stat", path=filename)["size"],
        len(content),
    )
    response = binary_api.get(resources + "/download", params={"path": filename})
    e2e_recorder.expect(
        "R8C2 device file bytes",
        (response.status_code, response.content == content),
        (200, True),
    )
    remove_file()
    e2e_recorder.expect(
        "R8C2 deleted file absent",
        binary_api.get(resources + "/download", params={"path": filename}).status_code,
        404,
    )
