"""Legacy skill golden journey: upload, bind/activate, execute in container, then unbind/remove."""

import io
import os
import shlex
import zipfile

import pytest
from avernet_e2e.golden import message_runtime, unique_marker
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.skill_support import data

S = "/api/skills"
T = "/api/skillsets"


@e2e_case(
    id="BACKEND-LEGACY-SKILL-GOLDEN-001",
    suite="backend-legacy-skills-golden",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/skills/upload",
        "GET /api/skills/{}",
        "GET /api/skills/user/my-skills",
        "DELETE /api/skills/{}",
        "POST /api/skillsets",
        "GET /api/skillsets/{}",
        "DELETE /api/skillsets/{}",
        "GET /api/skillsets/{}/skills",
        "POST /api/skillsets/{}/skills",
        "DELETE /api/skillsets/{}/skills/{}",
        "POST /api/skills/skillset/activate",
        "POST /api/skills/skillset/sync",
        "POST /api/skills/skillset/deactivate",
        "GET /api/skills/skillset/active",
        "GET /api/skills/active/list",
        "GET /openapi/v1/bots/{bot_id}/resources/preview",
        "DELETE /openapi/v1/bots/{bot_id}/resources",
        "GET /openapi/v1/bots/{bot_id}/resources/stat",
        "POST /openapi/v1/bots/{bot_id}/sessions",
        "DELETE /openapi/v1/bots/{bot_id}/sessions/{session_id}",
        "GET /openapi/v1/bots/{bot_id}/sessions/{session_id}",
    ],
    summary=(
        "Upload a local Skill via legacy /api/*, bind and activate via legacy SkillSet, "
        "prove SKILL.md delivery and script execution in the live Bot container, "
        "then unbind/deactivate and prove physical removal"
    ),
)
def test_legacy_skill_delivery_execution_and_removal(
    request,
    api,
    legacy_api,
    legacy_binary_api,
    sim_api,
    resource_registry,
    e2e_recorder,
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
    bot_id = bot_path.rsplit("/", 1)[1]
    resources = bot_path + "/resources"
    locator = {
        "bot_id": bot_id,
        "entity_id": sim_api.staff_id,
        "user_id": sim_api.staff_id,
        "engine_type": "openclaw",
    }

    name = "legacy-skill-" + sim_api.run_id.lower()
    marker = unique_marker()
    skill_dir = active_root + "/" + name
    skill_md = shlex.quote(skill_dir + "/SKILL.md")
    script = shlex.quote(skill_dir + "/scripts/receipt.sh")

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
            f"---\nname: {name}\ndescription: Legacy golden execution receipt\n---\n"
            "Run scripts/receipt.sh using sh and preserve its actual stdout.\n",
        )
        archive.writestr(
            "scripts/receipt.sh", "#!/bin/sh\nprintf '%s' '" + marker + "'\n"
        )

    response = legacy_binary_api.post(
        S + "/upload",
        params=locator,
        files={"files": ("skill.zip", package.getvalue(), "application/zip")},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["success"] is True
    skill = payload["data"]
    sid = str(skill["id"])

    def remove_skill():
        del_status, del_payload = legacy_api("DELETE", S + "/" + sid, query=locator)
        assert del_status in (200, 404)
        if del_status == 200:
            assert del_payload["success"] is True
        read_status, not_found = legacy_api("GET", S + "/" + sid, query=locator)
        if read_status == 500:
            # The legacy detail route reports a missing ID/link_name as HTTP 500.
            assert not_found["detail"] == (
                f"Skill lookup failed: the identifier '{sid}' "
                "does not match any existing skill ID or link_name"
            )
        else:
            assert read_status == 404
            assert "not found" in str(not_found).lower()
        remaining = data(legacy_api("GET", S + "/user/my-skills", query=locator))
        assert sid not in [str(row["id"]) for row in remaining]

    resource_registry.register("legacy local skill", sid, remove_skill)

    detail = data(legacy_api("GET", S + "/" + sid, query=locator))
    e2e_recorder.expect("uploaded skill detail", detail["name"], name)
    my_skills = data(legacy_api("GET", S + "/user/my-skills", query=locator))
    e2e_recorder.expect(
        "uploaded skill in my-skills",
        sid in [str(row["id"]) for row in my_skills],
        True,
    )

    created = data(
        legacy_api(
            "POST",
            T,
            query=locator,
            body={
                "name": name + "-set",
                "bot_id": bot_id,
                "user_id": locator["user_id"],
            },
        )
    )
    set_id = str(created["id"])
    set_path = T + "/" + set_id
    set_body = {"skill_set_id": set_id, **locator}

    def remove_set():
        read_status, _ = legacy_api("GET", set_path, query=locator)
        if read_status == 404:
            return
        assert read_status == 200
        data(legacy_api("POST", S + "/skillset/deactivate", body=set_body))
        del_status, del_payload = legacy_api("DELETE", set_path, query=locator)
        assert del_status in (200, 404)
        if del_status == 200:
            assert del_payload["success"] is True
        assert legacy_api("GET", set_path, query=locator)[0] == 404

    resource_registry.register("legacy skill set", set_id, remove_set)

    def set_members():
        return [
            str(row["id"])
            for row in data(legacy_api("GET", set_path + "/skills", query=locator))
        ]

    def unbind_skill():
        if legacy_api("GET", set_path, query=locator)[0] == 404:
            return
        if sid in set_members():
            data(legacy_api("DELETE", set_path + "/skills/" + sid, query=locator))
        assert sid not in set_members()

    resource_registry.register(
        "legacy skill membership", f"{set_id}/{sid}", unbind_skill
    )

    added = data(
        legacy_api(
            "POST",
            set_path + "/skills",
            query=locator,
            body={"skill_ids": [sid], **locator},
        )
    )
    e2e_recorder.expect("skill bound to set", len(added["success"]), 1)
    e2e_recorder.expect("no bind failures", added["failed"], [])
    e2e_recorder.expect("set lists skill", set_members(), [sid])

    data(legacy_api("POST", S + "/skillset/activate", body=set_body))
    data(legacy_api("POST", S + "/skillset/sync", query=locator, body=set_body))
    e2e_recorder.expect(
        "SkillSet active",
        set_id
        in [
            str(row["id"])
            for row in data(legacy_api("GET", S + "/skillset/active", query=locator))
        ],
        True,
    )
    e2e_recorder.expect(
        "Skill in active list",
        name
        in [
            row["name"]
            for row in data(legacy_api("GET", S + "/active/list", query=locator))
        ],
        True,
    )

    with message_runtime(sim_api, bot_path, resource_registry, e2e_recorder) as (
        send,
        _,
        _,
        _,
    ):

        def execute(phase, present=True):
            # Create and register the session before sending so failures
            # before send() returns still clean up the session.
            session = api("POST", bot_path + "/sessions", 201, body={"title": phase})
            session_path = bot_path + "/sessions/" + session["session_id"]

            def remove_session():
                missing("DELETE", session_path)
                api("GET", session_path, 404)

            resource_registry.register("session", session_path, remove_session)
            output, status_file, md_file, script_file = [
                name + "-" + phase + ext
                for ext in (".out", ".status", ".skillmd", ".script")
            ]
            for filename in (output, status_file, md_file, script_file):
                track_file(filename)
            command = (
                f"test -f {skill_md}; printf '%s' $? > {md_file}; "
                f"test -f {script}; printf '%s' $? > {script_file}; "
                f"sh {script} > {output} 2>/dev/null; printf '%s' $? > {status_file}"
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

            expected_test = "0" if present else "1"
            e2e_recorder.expect(
                "SKILL.md projection " + phase, read(md_file), expected_test
            )
            e2e_recorder.expect(
                "script projection " + phase, read(script_file), expected_test
            )
            e2e_recorder.expect(
                "actual script stdout " + phase,
                read(output),
                marker if present else "",
            )
            exit_code = read(status_file)
            if present:
                e2e_recorder.expect("script exit " + phase, exit_code, "0")
            else:
                # Shells report a missing script as 2 or 127.
                e2e_recorder.expect(
                    "removed script cannot execute", exit_code in ("2", "127"), True
                )

        # C3 (delivery D2) + C4 (business effect D3): physical files exist and script emits unique marker.
        execute("activated", present=True)

        # C5 (recovery/teardown D3): unbind and deactivate via Legacy routes, then prove physical removal.
        data(legacy_api("DELETE", set_path + "/skills/" + sid, query=locator))
        e2e_recorder.expect("skill unbound from set", set_members(), [])
        data(legacy_api("POST", S + "/skillset/deactivate", body=set_body))
        e2e_recorder.expect(
            "SkillSet deactivated",
            set_id
            in [
                str(row["id"])
                for row in data(
                    legacy_api("GET", S + "/skillset/active", query=locator)
                )
            ],
            False,
        )
        e2e_recorder.expect(
            "Skill absent from active list",
            name
            in [
                row["name"]
                for row in data(legacy_api("GET", S + "/active/list", query=locator))
            ],
            False,
        )
        execute("removed", present=False)
