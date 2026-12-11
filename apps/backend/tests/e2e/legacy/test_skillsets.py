"""Legacy skill HTTP contracts; external runtime journeys require live proof."""

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.skill_support import data
from tests.e2e.legacy.skill_support import skill_bot as skill_bot
from tests.e2e.legacy.skill_support import local_package as local_package

S = "/api/skills"
T = "/api/skillsets"
H = "/api/v1/skill-center"


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-001",
    suite="backend-legacy-skillsets",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/skillsets",
        "GET /api/skillsets",
        "GET /api/skillsets/{}",
        "PUT /api/skillsets/{}",
        "DELETE /api/skillsets/{}",
    ],
    summary="Missing Bot collection operations reject access and leave no SkillSet",
)
def test_collection_guards(legacy_signed_api, e2e_recorder, resource_registry):
    call, owner = legacy_signed_api
    query = {"bot_id": "missing", "user_id": owner}
    for method, suffix, body in (
        ("POST", "", {"name": "Isolated", **query}),
        ("GET", "", None),
        ("GET", "/99999999", None),
        ("PUT", "/99999999", {"name": "Renamed", **query}),
        ("DELETE", "/99999999", None),
    ):
        _, result = call(method, T + suffix, 404, query=query, body=body)
        e2e_recorder.expect(
            "missing Bot " + method + suffix, result["detail"], "Skill set not found"
        )


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-002",
    suite="backend-legacy-skillsets",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skillsets/with-mcps",
        "GET /api/skillsets/resources",
        "GET /api/skillsets/{}/skills",
        "POST /api/skillsets/{}/skills",
        "DELETE /api/skillsets/{}/skills/{}",
    ],
    summary="Missing Bot cannot expose aggregate resources or mutate SkillSet members",
)
def test_membership_guards(legacy_signed_api, e2e_recorder, resource_registry):
    call, owner = legacy_signed_api
    query = {"bot_id": "missing", "user_id": owner, "entity_id": owner}
    for method, suffix, body in (
        ("GET", "/with-mcps", None),
        ("GET", "/resources", None),
        ("GET", "/99999999/skills", None),
        ("POST", "/99999999/skills", {"skill_ids": ["99999999"], **query}),
        ("DELETE", "/99999999/skills/99999999", None),
    ):
        _, result = call(method, T + suffix, 404, query=query, body=body)
        e2e_recorder.expect(
            "missing membership " + method + suffix,
            result["detail"],
            "Skill set not found",
        )


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-003",
    suite="backend-legacy-skillsets",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skillsets/{}/mcps",
        "POST /api/skillsets/{}/mcps",
        "DELETE /api/skillsets/{}/mcps/{}",
    ],
    summary="Missing Bot cannot read or attach MCP membership",
)
def test_mcp_guards(legacy_signed_api, e2e_recorder, resource_registry):
    call, owner = legacy_signed_api
    query = {"bot_id": "missing", "user_id": owner, "entity_id": owner}
    for method, suffix, body in (
        ("GET", "", None),
        ("POST", "", {"server_code": "missing"}),
        ("DELETE", "/missing", None),
    ):
        _, result = call(
            method, T + "/99999999/mcps" + suffix, 404, query=query, body=body
        )
        e2e_recorder.expect(
            "MCP scope rejected " + method, result["detail"], "Skill set not found"
        )


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-004",
    suite="backend-legacy-skillsets",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/skillsets/default/ensure",
        "GET /api/skillsets/default/current",
        "DELETE /api/skillsets/{}/clis/{}",
    ],
    summary="Detached Default ensure is idempotent and missing Set CLI exclusion fails",
)
def test_default_guards(legacy_signed_api, e2e_recorder, resource_registry):
    call, owner = legacy_signed_api
    query = {"bot_id": "missing", "user_id": owner}
    initial = data(call("POST", T + "/default/ensure", query=query))
    repeated = data(call("POST", T + "/default/ensure", query=query))
    current = data(call("GET", T + "/default/current", query=query))
    e2e_recorder.expect(
        "Default idempotence",
        (initial["id"], repeated["id"]),
        (current["id"], current["id"]),
    )
    _, result = call("DELETE", T + "/99999999/clis/missing", 404, query=query)
    assert result["detail"] == "Default CLI or SkillSet not found"


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-005",
    suite="backend-legacy-skillsets",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skillsets/admin/init-and-sync",
        "POST /api/skillsets/admin/set-default-skills",
        "POST /api/skillsets/admin/set-default-skills-fast",
        "POST /api/skillsets/admin/fix-git-path",
        "POST /api/skillsets/admin/set-skillset-active",
    ],
    summary="Isolated Default replacement and dry-run repair preserve an empty corpus",
)
def test_admin_contracts(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    _, initial = call("GET", T + "/admin/init-and-sync")
    assert initial["success"] is True
    assert initial["sync"]["scanned"] >= initial["sync"]["added"] >= 0
    for suffix in ("set-default-skills", "set-default-skills-fast"):
        _, result = call("POST", T + "/admin/" + suffix, body={"skill_ids": []})
        assert result["success"] is True
    before = data(call("GET", S))
    _, repair = call("POST", T + "/admin/fix-git-path", body={"dry_run": True})
    assert repair["success"] is True
    assert repair["checked"] >= repair["fixed"] + repair["unchanged"]
    assert all(row["action"] == "needs_fix" for row in repair["details"])
    assert data(call("GET", S)) == before
    body = {"env": "dev", "skillset_id": "99999999", "is_active": 2}
    _, invalid = call("POST", T + "/admin/set-skillset-active", 400, body=body)
    assert invalid["detail"] == "is_active must be 0 or 1"
    _, unchanged = call(
        "POST", T + "/admin/set-skillset-active", body={**body, "is_active": 0}
    )
    e2e_recorder.expect("missing set changed no rows", unchanged["updated_count"], 0)


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-006",
    suite="backend-legacy-skillsets",
    layer="simulator",
    state="draft",
    covers=[
        "GET /api/skills/active/list",
        "GET /api/skills/skillset/current",
        "POST /api/skills/skillset/sync",
        "POST /api/skills/skillset/activate",
        "POST /api/skills/skillset/deactivate",
        "GET /api/skills/skillset/active",
        "DELETE /api/skillsets/{}",
    ],
    summary="Activate a local SkillSet, protect deletion and reconcile device projections after deactivation",
)
def test_activation(local_package, legacy_api, resource_registry, e2e_recorder):
    bot, skill, text, locator = local_package
    created = data(
        legacy_api(
            "POST",
            T,
            query=locator,
            body={
                "name": "p2a-set-" + bot.replace("_", "-"),
                "bot_id": bot,
                "user_id": locator["user_id"],
            },
        )
    )
    sid = str(created["id"])
    path = T + "/" + sid
    body = {"skill_set_id": sid, **locator}

    def remove():
        data(legacy_api("POST", S + "/skillset/deactivate", body=body))
        data(legacy_api("DELETE", path, query=locator))
        assert legacy_api("GET", path, query=locator)[0] == 404

    resource_registry.register("local SkillSet", sid, remove)
    data(
        legacy_api(
            "POST",
            path + "/skills",
            query=locator,
            body={"skill_ids": [skill["id"]], **locator},
        )
    )
    data(legacy_api("POST", S + "/skillset/activate", body=body))
    data(legacy_api("POST", S + "/skillset/sync", query=locator, body=body))
    active = data(legacy_api("GET", S + "/skillset/active", query=locator))
    assert sid in [str(row["id"]) for row in active]
    data(legacy_api("GET", S + "/skillset/current", query=locator))
    rows = data(legacy_api("GET", S + "/active/list", query=locator))
    assert skill["name"] in [row["name"] for row in rows]
    status, result = legacy_api("DELETE", path, query=locator)
    assert status == 400 and "SKILL_SET_ACTIVE" in str(result)
    data(legacy_api("POST", S + "/skillset/deactivate", body=body))
    e2e_recorder.expect(
        "SkillSet deactivated",
        sid
        in [
            str(row["id"])
            for row in data(legacy_api("GET", S + "/skillset/active", query=locator))
        ],
        False,
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLSETS-007",
    suite="backend-legacy-skillsets",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/skills/market/activate-batch",
        "POST /api/skillsets/sync-skills",
        "POST /api/v1/skill-center/refresh-bot",
        "GET /api/v1/skill-center/verify-symlinks",
    ],
    summary="Reconcile Center batch activation, full sync, refresh and nonempty symlink report",
)
def test_center_distribution(legacy_api, baseline, e2e_recorder, resource_registry):
    bot = baseline("SIM_TEST_DISPOSABLE_CENTER_BOT_ID")
    uuid = baseline("SIM_TEST_MATERIALIZED_SKILL_UUID")
    owner = baseline("SIM_STAFF_ID")

    def restore_bot_activation():
        sync_status, sync_payload = legacy_api(
            "POST", T + "/sync-skills", query={"bot_id": bot, "user_id": owner}
        )
        assert sync_status == 200 and sync_payload["success"] is True
        verify_status, report = legacy_api(
            "GET", H + "/verify-symlinks", query={"bot_id": bot, "owner_id": owner}
        )
        assert verify_status == 200 and report["failed"] == 0

    resource_registry.register("center bot distribution", bot, restore_bot_activation)
    status, result = legacy_api(
        "POST",
        S + "/market/activate-batch",
        query={"bot_id": bot},
        body={"skill_paths": ["center://" + uuid]},
    )
    assert status == 200 and result["success"] is True
    status, result = legacy_api(
        "POST", T + "/sync-skills", query={"bot_id": bot, "user_id": owner}
    )
    assert status == 200 and result["success"] is True
    status, result = legacy_api(
        "POST",
        H + "/refresh-bot",
        body={"bot_id": bot, "owner_id": owner, "skill_uuid": uuid},
    )
    assert status == 200 and result["success"] is True and result["skill_uuid"] == uuid
    status, result = legacy_api(
        "GET", H + "/verify-symlinks", query={"bot_id": bot, "owner_id": owner}
    )
    e2e_recorder.expect("symlink report", status, 200)
    assert result["total"] > 0 and result["failed"] == 0
