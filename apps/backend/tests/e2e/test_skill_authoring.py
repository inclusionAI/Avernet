import json
import pytest
from avernet_e2e.marker import e2e_case


@pytest.fixture
def team_skills(api, sim_api, track):
    root = "/openapi/v1/bots/spaces"
    space = api(
        "POST",
        root + "/create",
        201,
        body={"space_name": "Skills-" + sim_api.run_id, "skipSC": True},
    )
    path = f"{root}/{space['space_id']}"
    track("space", path, read_path=path + "/members")
    return path + "/skills"


@pytest.fixture
def draft(team_skills, binary_api, api, sim_api, resource_registry):
    name = "skill-" + sim_api.run_id.lower()
    text = f"---\nname: {name}\ndescription: Review a note\n---\nReview it.\n"
    response = binary_api.post(
        team_skills,
        files=[("files", ("SKILL.md", text, "text/markdown"))],
        data={"file_paths": json.dumps(["SKILL.md"])},
        headers={"Idempotency-Key": sim_api.run_id},
    )
    assert response.status_code == 201
    skill = response.json()["data"]
    path = f"{team_skills}/{skill['skill_id']}"

    register_draft(path, api, resource_registry)
    return path, text


def register_draft(path, api, resource_registry):
    def discard():
        revision = api("GET", path)["draft"]["revision_id"]
        lease = api("POST", path + "/draft/lease/takeover")
        api(
            "DELETE",
            path + "/draft",
            expected_revision_id=revision,
            fencing_token=lease["fencing_token"],
        )
        api("GET", path, 404)

    resource_registry.register("unpublished skill", path, discard)


@e2e_case(
    id="BACKEND-AUTHOR-001",
    suite="backend-space-skill-authoring",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/skills",
        "GET /openapi/v1/bots/spaces/{space_id}/skills",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/files",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/files/{path}",
        "PUT /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/files/{path}",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/lease",
        "PUT /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/lease",
        "DELETE /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/lease",
        "DELETE /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft",
    ],
    summary="Edit a team skill under lease, reject a stale revision and read the winning contents",
)
def test_revision_conflict(draft, api, sim_api, e2e_recorder):
    path, original = draft
    root = path + "/draft"
    tree = api("GET", root + "/files")
    e2e_recorder.expect(
        "uploaded file", [r["path"] for r in tree["files"]], ["SKILL.md"]
    )
    lease = api("PUT", root + "/lease")
    token = lease["fencing_token"]
    e2e_recorder.expect(
        "held by owner", api("GET", root + "/lease")["holder_user_id"], sim_api.staff_id
    )
    file = root + "/files/SKILL.md"
    body = {
        "expected_revision_id": tree["revision_id"],
        "fencing_token": token,
        "content": original + "Owner edit.",
    }
    saved = api("PUT", file, body=body)
    api("PUT", file, 409, body={**body, "content": original + "Stale edit."})
    current = api("GET", file)
    e2e_recorder.expect(
        "winner persisted",
        (current["revision_id"], current["content"]),
        (saved["revision_id"], body["content"]),
    )
    api("DELETE", root + "/lease", fencing_token=token)
    e2e_recorder.expect("lease released", api("GET", root + "/lease")["state"], "FREE")
    listed = api("GET", path.rsplit("/", 1)[0])["items"]
    e2e_recorder.expect(
        "draft remains listed", str(listed[0]["skill_id"]), path.rsplit("/", 1)[1]
    )


@e2e_case(
    id="BACKEND-AUTHOR-002",
    suite="backend-space-skill-grants",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/lease/takeover",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/grants",
        "PUT /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/managers/{manager_user_id}",
        "DELETE /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/managers/{manager_user_id}",
        "PUT /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/editor-approval-policy",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/editor-approval-policy",
    ],
    summary="Grant manager access to a team member and revoke it while retaining the original owner",
)
def test_manager_lifecycle(draft, api, sim_api, resource_registry, e2e_recorder):
    import os

    path, _ = draft
    other = os.environ.get("SIM_OTHER_STAFF_ID", "002")
    members = path.split("/skills/")[0] + "/members"
    api("POST", members, 201, body={"member_user_id": other})
    resource_registry.register(
        "member", other, lambda: api("DELETE", members + "/" + other)
    )
    manager = path + "/managers/" + other
    api("PUT", manager)

    def revoke():
        if any(r["user_id"] == other for r in api("GET", path + "/grants")["managers"]):
            api("DELETE", manager)
        assert other not in [
            r["user_id"] for r in api("GET", path + "/grants")["managers"]
        ]

    resource_registry.register("skill manager", other, revoke)
    grants = api("GET", path + "/grants")
    e2e_recorder.expect(
        "manager assigned",
        [(r["user_id"], r["role"]) for r in grants["managers"]],
        [(other, "MANAGER")],
    )
    member = sim_api.clone_as(staff_id=other)
    lease = path + "/draft/lease"
    status, payload = member.request("PUT", lease, query={"user_id": other})
    e2e_recorder.expect("manager acquired lease", status, 200)
    held = payload["data"]
    takeover = api("POST", lease + "/takeover")
    e2e_recorder.expect(
        "owner fenced manager",
        (takeover["holder_user_id"], takeover["fencing_token"] > held["fencing_token"]),
        (sim_api.staff_id, True),
    )
    policy = path + "/editor-approval-policy"
    flag = "auto_approve_editor_requests"
    changed = not api("GET", policy)[flag]
    api("PUT", policy, body={flag: changed})
    e2e_recorder.expect("policy saved", api("GET", policy)[flag], changed)
    revoke()
    e2e_recorder.expect(
        "owner retained",
        api("GET", path + "/grants")["owner"]["user_id"],
        sim_api.staff_id,
    )


@e2e_case(
    id="BACKEND-AUTHOR-003",
    suite="backend-skill-publication",
    layer="simulator",
    state="draft",
    covers=[
        "GET /openapi/v1/bots/spaces/{space_id}/skills/consumable",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/versions",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/versions/{version}",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/versions/{version}/files",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/versions/{version}/files/{path}",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/publications",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/publication-impact",
    ],
    summary="Distinguish an editable folder draft from an available published package",
)
def test_unpublished_package(draft, api, sim_api, e2e_recorder):
    path, text = draft
    versions = path + "/versions"
    e2e_recorder.expect("no published versions", api("GET", versions)["total"], 0)
    for suffix in ("", "/files", "/files/SKILL.md"):
        api("GET", versions + "/1" + suffix, 404)
    for suffix in ("/publications", "/publication-impact"):
        e2e_recorder.expect(
            "empty publication state " + suffix, api("GET", path + suffix)["items"], []
        )
    consumable = api("GET", path.rsplit("/", 1)[0] + "/consumable")["items"]
    e2e_recorder.expect(
        "draft not consumable",
        path.rsplit("/", 1)[1] in [str(r["skill_id"]) for r in consumable],
        False,
    )
    e2e_recorder.expect(
        "draft still readable",
        api("GET", path + "/draft/files/SKILL.md")["content"],
        text,
    )


@e2e_case(
    id="BACKEND-AUTHOR-004",
    suite="backend-skill-lifecycle-guards",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/upgrade",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/versions/{version}/copy",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/editor-requests",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/offline-impact",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/offline",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/owner-transfer",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/publications",
        "GET /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/publications/{attempt_id}",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/publications/{attempt_id}/retry",
    ],
    summary="Refuse offline and ownership transitions that would orphan an editable team draft",
)
def test_draft_transition_guards(draft, api, binary_api, sim_api, e2e_recorder):
    path, original = draft
    for action, status in (("draft/upgrade", 404), ("versions/1/copy", 409)):
        response = binary_api.post(
            path + "/" + action,
            headers={"Idempotency-Key": sim_api.run_id + "-" + action.split("/")[0]},
        )
        e2e_recorder.expect(action + " rejected", response.status_code, status)
    api(
        "POST",
        path + "/editor-requests",
        409,
        body={"reason": "Request edit rights as owner"},
    )
    impact = api("GET", path + "/offline-impact")
    e2e_recorder.expect(
        "draft blocks offline",
        (impact["blocked"], "DRAFT" in [i["kind"] for i in impact["items"]]),
        (True, True),
    )
    api("POST", path + "/offline", 409)
    api(
        "POST",
        path + "/owner-transfer",
        409,
        body={"new_owner_user_id": "outside-" + sim_api.run_id},
    )
    e2e_recorder.expect(
        "owner retained",
        api("GET", path + "/grants")["owner"]["user_id"],
        sim_api.staff_id,
    )
    api("POST", path + "/publications", 422)  # Missing required idempotency key.
    attempt = path + "/publications/1"
    api("GET", attempt, 404)
    api("POST", attempt + "/retry", 404)
    e2e_recorder.expect(
        "no publication created", api("GET", path + "/publications")["items"], []
    )
    e2e_recorder.expect(
        "draft retained",
        api("GET", path + "/draft/files/SKILL.md")["content"],
        original,
    )


@e2e_case(
    id="BACKEND-AUTHOR-005",
    suite="backend-skill-git-source",
    layer="simulator",
    state="draft",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/skills/import-from-git",
        "POST /openapi/v1/bots/spaces/{space_id}/skills/{skill_id}/draft/refresh-from-git",
    ],
    summary="Replay a Git import and refresh a pinned draft without changing its source commit or content",
)
def test_git_snapshot(
    team_skills, api, binary_api, baseline, sim_api, resource_registry, e2e_recorder
):
    body = {
        "git_url": baseline("SIM_TEST_SKILL_GIT_URL"),
        "branch": baseline("SIM_TEST_SKILL_GIT_BRANCH"),
    }
    headers = {"Idempotency-Key": sim_api.run_id}

    def fetch():
        response = binary_api.post(
            team_skills + "/import-from-git", json=body, headers=headers
        )
        response.raise_for_status()
        return response.json()["data"]

    skill = fetch()
    path = f"{team_skills}/{skill['skill_id']}"
    register_draft(path, api, resource_registry)
    e2e_recorder.expect("replayed skill", fetch()["skill_id"], skill["skill_id"])
    file = path + "/draft/files/SKILL.md"
    original = api("GET", file)["content"]
    lease = api("PUT", path + "/draft/lease")
    updated = api(
        "POST",
        path + "/draft/refresh-from-git",
        body={
            "expected_revision_id": skill["draft"]["revision_id"],
            "fencing_token": lease["fencing_token"],
        },
    )
    e2e_recorder.expect(
        "pinned commit",
        updated["source_commit_sha"],
        baseline("SIM_TEST_SKILL_GIT_COMMIT"),
    )
    e2e_recorder.expect("unchanged manifest", api("GET", file)["content"], original)
