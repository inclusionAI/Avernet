"""R3 permits one effective Set source; test rejection and safe transfer."""

import io
import os
import shlex
import zipfile

import pytest
from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-GOLDEN-SKILL-OWNERSHIP-001",
    suite="backend-skill-ownership-golden",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/skills",
        "GET /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skills/{skill_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "POST /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/deactivate",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}",
        "GET /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills",
        "PUT /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "DELETE /openapi/v1/bots/{bot_id}/skill-sets/{set_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}",
    ],
    summary="Reject a second active Set owner without disrupting execution, transfer ownership, then remove the final runtime projection",
)
def test_exclusive_skill_ownership(
    request, api, binary_api, sim_api, resource_registry, e2e_recorder
):
    # Supply the ACTIVE directory from the target engine's layout contract,
    # never its complete content store. No engine-specific path belongs here.
    active_root = os.environ.get("SIM_ACTIVE_SKILLS_ROOT", "").rstrip("/")
    if not active_root:
        e2e_recorder.mark_blocked(
            "SIM_ACTIVE_SKILLS_ROOT must name the active projection"
        )
        pytest.skip("Active Skill layout is required")
    assert active_root.startswith("/") and ".." not in active_root.split("/")
    bot_path = request.getfixturevalue("golden_bot_path")
    resources = bot_path + "/resources"
    name = "ownership-" + sim_api.run_id.lower()
    marker = unique_marker()
    script = shlex.quote(active_root + "/" + name + "/scripts/receipt.sh")

    def missing(method, route, **query):
        status, _ = sim_api.request(
            method, route, query={"user_id": sim_api.staff_id, **query}
        )
        assert status in (200, 404)

    def track_file(filename):
        def remove():
            missing("DELETE", resources, path=filename)
            api("GET", resources + "/stat", 404, path=filename)

        resource_registry.register("workspace receipt", filename, remove)

    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "SKILL.md",
            f"---\nname: {name}\ndescription: Exclusive ownership receipt\n---\n"
            "Run scripts/receipt.sh using sh and preserve its actual stdout.\n",
        )
        archive.writestr(
            "scripts/receipt.sh", "#!/bin/sh\nprintf '%s' '" + marker + "'\n"
        )
    response = binary_api.post(
        bot_path + "/skills",
        content=package.getvalue(),
        headers={"Content-Type": "application/zip"},
    )
    assert response.status_code == 201
    sid = response.json()["data"]["skill"]["skill_id"]
    skill_path = bot_path + "/skills/" + sid

    def remove_skill():
        missing("DELETE", skill_path)
        api("GET", skill_path, 404)

    resource_registry.register("uploaded skill", sid, remove_skill)
    sets = []
    for suffix in ("a", "b"):
        item = api(
            "POST", bot_path + "/skill-sets", 201, body={"name": name + "-" + suffix}
        )
        path = bot_path + "/skill-sets/" + item["id"]

        def remove_set(path=path):
            # Membership has a separate cleaner: a failed member removal must
            # not prevent the registry from attempting Set and Bot cleanup.
            if api("GET", path)["is_active"]:
                api("POST", path + "/deactivate")
            missing("DELETE", path)
            api("GET", path, 404)

        resource_registry.register("skill set", item["id"], remove_set)
        e2e_recorder.expect("new Set is active", api("GET", path)["is_active"], True)
        sets.append(path)

    def members(path):
        return [row["skill_id"] for row in api("GET", path + "/skills")]

    # Register BOTH attempted memberships before either write, so partial
    # writes and a rejected command that unexpectedly mutates are cleaned too.
    for path in sets:

        def unbind(path=path):
            if sid in members(path):
                api("DELETE", path + "/skills/" + sid)
            assert sid not in members(path)

        resource_registry.register("skill membership", path + "/" + sid, unbind)

    api("PUT", sets[0] + "/skills/" + sid)
    with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
        send,
        _,
        _,
        _,
    ):

        def execute(phase, present=True):
            # Create and register the session before sending, including failures
            # that happen before send() returns a result/session identifier.
            session = api("POST", bot_path + "/sessions", 201, body={"title": phase})
            session_path = bot_path + "/sessions/" + session["session_id"]

            def remove_session():
                missing("DELETE", session_path)
                api("GET", session_path, 404)

            resource_registry.register("session", session_path, remove_session)
            output, status, projection = [
                name + "-" + phase + ext for ext in (".out", ".status", ".projection")
            ]
            for filename in (output, status, projection):
                track_file(filename)
            command = (
                f"test -f {script}; printf '%s' $? > {projection}; "
                f"sh {script} > {output} 2>/dev/null; printf '%s' $? > {status}"
            )
            result = send(
                "Use the real workspace shell tool to execute this command exactly; "
                "do not synthesize files or run a stored/cached copy of the Skill: "
                + command,
                session_id=session["session_id"],
            )
            e2e_recorder.expect(
                "requested session", result["session_id"], session["session_id"]
            )

            def read(filename):
                return api("GET", resources + "/preview", path=filename)["content"]

            e2e_recorder.expect(
                "active device projection " + phase,
                read(projection),
                "0" if present else "1",
            )
            e2e_recorder.expect(
                "actual script stdout " + phase, read(output), marker if present else ""
            )
            exit_code = read(status)
            if present:
                e2e_recorder.expect("script exit " + phase, exit_code, "0")
            else:
                # sh cannot open a removed script; 127 (missing shell) is not
                # accepted as evidence of Skill uninstallation.
                e2e_recorder.expect("removed script cannot execute", exit_code, "2")

        e2e_recorder.expect("Set A owns skill", members(sets[0]), [sid])
        execute("installed")
        status, envelope = sim_api.request(
            "PUT", sets[1] + "/skills/" + sid, query={"user_id": sim_api.staff_id}
        )
        e2e_recorder.expect("second owner rejected", status, 409)
        e2e_recorder.expect("R3 conflict code", envelope["code"], 409203)
        e2e_recorder.expect("Set A preserved", members(sets[0]), [sid])
        e2e_recorder.expect("Set B unchanged", members(sets[1]), [])
        e2e_recorder.expect(
            "installation preserved", api("GET", skill_path)["active"], True
        )
        execute("rejected")
        api("DELETE", sets[0] + "/skills/" + sid)
        e2e_recorder.expect("Set A released", members(sets[0]), [])
        api("PUT", sets[1] + "/skills/" + sid)
        e2e_recorder.expect("Set B owns skill", members(sets[1]), [sid])
        execute("transferred")
        api("DELETE", sets[1] + "/skills/" + sid)
        e2e_recorder.expect("final membership removed", members(sets[1]), [])
        e2e_recorder.expect(
            "no remaining owner", api("GET", skill_path)["active"], False
        )
        execute("removed", present=False)
