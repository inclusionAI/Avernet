"""Legacy collaborator, lock and access policy HTTP contracts."""

import os

import pytest

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked, rejected
from tests.e2e.legacy.publication_support import http_publication as http_publication

C = "/api/bot/collaborator"
A = "/api/v1/access"


@e2e_case(
    id="BACKEND-LEGACY-COLLAB-001", layer="service-api",
    suite="backend-legacy-collaborators", state="ready",
    covers=["POST /api/bot/collaborator/add_for_others",
            "POST /api/bot/collaborator/batch-list", "POST /api/bot/collaborator/check_permission"],
    summary="Ordinary actors cannot add for others and invalid batches or levels create no grants",
)
def test_collaborator_guards(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    locator = {"bot_id": "missing", "owner_id": owner}
    _, denied = call("POST", C + "/add_for_others", body={**locator, "user_id": "other"})
    rejected(denied, 403)
    for ids in ([], [f"missing-{i}" for i in range(101)]):
        _, invalid = call("POST", C + "/batch-list", body={"bot_ids": ids})
        rejected(invalid, 400)
    _, invalid = call("POST", C + "/check_permission", body={**locator, "required_level": "invalid"})
    rejected(invalid, 400)
    data = checked(call("POST", C + "/batch-list", body={"bot_ids": ["missing", "missing"]}))
    e2e_recorder.expect("no grants", data["collaborators"], [])


@e2e_case(
    id="BACKEND-LEGACY-COLLAB-002", layer="service-api",
    suite="backend-legacy-collaborators", state="ready",
    covers=["POST /api/bot/collaborator/lock/acquire", "POST /api/bot/collaborator/lock/release",
            "POST /api/bot/collaborator/lock/steal", "GET /api/bot/collaborator/lock/info",
            "POST /api/bot/collaborator/session-lock/acquire", "POST /api/bot/collaborator/session-lock/release",
            "POST /api/bot/collaborator/session-lock/steal", "GET /api/bot/collaborator/session-lock/info"],
    summary="Missing Bot and session lock targets fail without a holder or grant",
)
def test_missing_locks(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    for family in ("lock", "session-lock"):
        locator = {"bot_id": "missing", "owner_id": owner}
        if family == "session-lock":
            locator["session_id"] = "session-" + e2e_recorder.case_run_id
        for action in ("acquire", "release", "steal"):
            path = f"{C}/{family}/{action}"
            _, invalid = call("POST", path, 422, body={})
            assert any("bot_id" in item["loc"] for item in invalid["detail"])
            _, result = call("POST", path, body=locator)
            rejected(result, 404 if family == "session-lock" else 500)
            e2e_recorder.expect("missing lock has no holder", result.get("data"), None)
        _, invalid = call("GET", f"{C}/{family}/info", 422)
        assert any("bot_id" in item["loc"] for item in invalid["detail"])
        _, info = call("GET", f"{C}/{family}/info", query=locator)
        if family == "session-lock":
            rejected(info, 404)
        else:
            assert info["success"] is True
            assert info["data"]["locked"] is False and info["data"]["lock"] is None


@e2e_case(
    id="BACKEND-LEGACY-ACCESS-001", layer="service-api",
    suite="backend-legacy-access", state="ready",
    covers=["GET /api/v1/access/check", "POST /api/v1/access/allow",
            "POST /api/v1/access/disallow", "GET /api/v1/access/quota"],
    summary="Explicit staff access cycles off on off and quota respects available capacity",
)
def test_access_policy(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    subject = "subject-" + owner
    body = {"entity_id": subject, "entity_type": "staff"}

    def disallow():
        checked(call("POST", A + "/disallow", body=body))
        assert checked(call("GET", A + "/check", actor=subject))["label"] == 0

    resource_registry.register("access policy", subject, disallow)
    for action, label in (("disallow", 0), ("allow", 1), ("disallow", 0)):
        assert checked(call("POST", A + "/" + action, body=body)) == body
        data = checked(call("GET", A + "/check", actor=subject))
        e2e_recorder.expect("subject access", (data["staffNo"], data["label"]), (subject, label))
    quota = checked(call("GET", A + "/quota"))
    assert quota["activeCount"] == 0 and quota["effectiveQuota"] == 0
    assert quota["quota"] == 0 and quota["totalLimit"] == 0
    assert isinstance(quota["updateTime"], str)


@e2e_case(
    id="BACKEND-LEGACY-ACCESS-002", layer="service-api",
    suite="backend-legacy-access", state="ready",
    covers=["PUT /api/v1/access/bots-ceiling", "GET /api/bots/ceiling"],
    summary="Personal Bot ceiling persists and rejects zero without changing the previous value",
)
def test_personal_ceiling(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    original = checked(call("GET", "/api/bots/ceiling"))["ceiling"]

    def restore():
        checked(call("PUT", A + "/bots-ceiling", body={"entity_id": owner, "ceiling": original}))
        assert checked(call("GET", "/api/bots/ceiling"))["ceiling"] == original

    resource_registry.register("personal ceiling", owner, restore)
    updated = original + 3
    result = checked(call("PUT", A + "/bots-ceiling", body={"entity_id": owner, "ceiling": updated}))
    assert result == {"entityId": owner, "ceiling": updated}
    _, invalid = call("PUT", A + "/bots-ceiling", 422, body={"entity_id": owner, "ceiling": 0})
    assert any("ceiling" in item["loc"] for item in invalid["detail"])
    e2e_recorder.expect("ceiling retained", checked(call("GET", "/api/bots/ceiling"))["ceiling"], updated)


@e2e_case(
    id="BACKEND-LEGACY-ACCESS-003", layer="service-api",
    suite="backend-legacy-access", state="ready",
    covers=["PUT /api/v1/access/spaces/{space_id}/bots-ceiling",
            "DELETE /api/v1/access/spaces/{space_id}/bots-ceiling"],
    summary="Team Space ceiling override resets idempotently before the Space is deleted",
)
def test_space_ceiling(legacy_signed_api, signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    public, _ = signed_api
    root = "/openapi/v1/bots/spaces"
    space = public("POST", root + "/create", 201, body={"space_name": owner, "skipSC": True})
    space_id = space["space_id"]
    path = f"{root}/{space_id}"

    def remove():
        public("DELETE", path)
        public("GET", path + "/members", 404)

    resource_registry.register("space", str(space_id), remove)
    policy = f"{A}/spaces/{space_id}/bots-ceiling"
    original = checked(call("DELETE", policy))["ceiling"]

    def reset():
        assert checked(call("DELETE", policy)) == {"spaceId": space_id, "ceiling": original}

    resource_registry.register("space ceiling", str(space_id), reset)
    result = checked(call("PUT", policy, body={"ceiling": original + 2}))
    e2e_recorder.expect("space override", result, {"spaceId": space_id, "ceiling": original + 2})
    _, invalid = call("PUT", policy, 422, body={"ceiling": 0})
    assert any("ceiling" in item["loc"] for item in invalid["detail"])
    reset()
    reset()


@pytest.fixture
def collaboration(http_publication, sim_api, resource_registry):
    journey = http_publication
    journey.create()
    locator = {"bot_id": journey.bot_id, "owner_id": sim_api.staff_id}
    other = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))

    def call(client, method, suffix, *, body=None, query=None):
        return checked(client.request(method, C + suffix, body=body, query=query))

    def release(client, session_id=None):
        family = "/session-lock" if session_id else "/lock"
        key = {**locator, **({"session_id": session_id} if session_id else {})}
        status, result = client.request("POST", C + family + "/release", body={**key, "force": True})
        assert status == 200 and (result["success"] is True or result.get("error_code") == 404)
        info = call(client, "GET", family + "/info", query=key)
        assert info["locked"] is False and info["lock"] is None

    def grant(role="admin", client=sim_api, suffix="/add"):
        resource_registry.register("grant attempt lock", journey.bot_id, lambda: release(sim_api))
        data = call(client, "POST", suffix, body={**locator, "user_id": other.staff_id, "role": role})
        grant_id = data["id"]

        def remove():
            rows = call(sim_api, "GET", "/list", query=locator)["collaborators"]
            if grant_id in [row["id"] for row in rows]:
                call(sim_api, "POST", "/remove", body={"id": grant_id})
            assert grant_id not in [row["id"] for row in call(sim_api, "GET", "/list", query=locator)["collaborators"]]

        resource_registry.register("collaborator", str(grant_id), remove)
        resource_registry.register("Bot lock", journey.bot_id, lambda: release(sim_api))
        release(sim_api)
        return data

    return locator, other, call, grant, release


@e2e_case(
    id="BACKEND-LEGACY-COLLAB-003", layer="simulator",
    suite="backend-legacy-collaborators", state="draft",
    covers=["POST /api/bot/collaborator/add", "POST /api/bot/collaborator/add_for_others",
            "GET /api/bot/collaborator/list", "POST /api/bot/collaborator/batch-list",
            "POST /api/bot/collaborator/update", "POST /api/bot/collaborator/remove",
            "POST /api/bot/collaborator/leave", "POST /api/bot/collaborator/check_permission",
            "GET /api/bots/by-owner-or-collaborator"],
    summary="Member grants promote to admin, revoke and leave with independent inventory readback",
)
def test_live_grants(collaboration, sim_api, resource_registry, e2e_recorder):
    locator, other, call, grant, release = collaboration
    member = grant("member")
    assert member["owner_id"] == sim_api.staff_id and member["operator_id"] == sim_api.staff_id
    rows = call(other, "GET", "/list", query=locator)["collaborators"]
    assert [row["role"] for row in rows if row["id"] == member["id"]] == ["member"]
    rows = call(other, "POST", "/batch-list", body={"bot_ids": [locator["bot_id"]]})["collaborators"]
    assert member["id"] in [row["id"] for row in rows]
    permission = call(other, "POST", "/check_permission", body={**locator, "required_level": "ADMIN"})
    assert permission["has_permission"] is False and permission["level"] == "MEMBER"
    inventory = checked(other.request("GET", "/api/bots/by-owner-or-collaborator"))["items"]
    assert locator["bot_id"] in [row["bot_id"] for row in inventory]
    call(sim_api, "POST", "/update", body={"id": member["id"], "role": "admin"})
    release(sim_api)
    permission = call(other, "POST", "/check_permission", body={**locator, "required_level": "ADMIN"})
    assert permission["has_permission"] is True and permission["level"] == "ADMIN"
    call(sim_api, "POST", "/remove", body={"id": member["id"]})
    release(sim_api)
    assert call(sim_api, "GET", "/list", query=locator)["collaborators"] == []
    grant("member")
    assert call(other, "POST", "/leave", body=locator)["deleted"] is True
    assert call(sim_api, "GET", "/list", query=locator)["collaborators"] == []
    inventory = checked(other.request("GET", "/api/bots/by-owner-or-collaborator"))["items"]
    assert locator["bot_id"] not in [row["bot_id"] for row in inventory]
    # Ordinary identity denial is independently covered even when no admin baseline exists.
    status, denied = sim_api.request("POST", C + "/add_for_others", body={**locator, "user_id": other.staff_id})
    assert status == 200
    rejected(denied, 403)
    admin_id = os.environ.get("SIM_COLLABORATOR_ADMIN_STAFF_ID")
    if not admin_id:
        reason = "SIM_COLLABORATOR_ADMIN_STAFF_ID absent: positive add_for_others requires configured collaborator_admin"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    admin = sim_api.clone_as(staff_id=admin_id)
    delegated = grant("member", admin, "/add_for_others")
    assert delegated["operator_id"] == sim_api.staff_id and delegated["owner_id"] == sim_api.staff_id


@e2e_case(
    id="BACKEND-LEGACY-COLLAB-004", layer="simulator",
    suite="backend-legacy-collaborators", state="draft",
    covers=["POST /api/bot/collaborator/lock/acquire", "POST /api/bot/collaborator/lock/release",
            "POST /api/bot/collaborator/lock/steal", "GET /api/bot/collaborator/lock/info"],
    summary="Bot lock reentry, contention, nonholder rejection and admin steal preserve holder identity",
)
def test_live_bot_locks(collaboration, sim_api, resource_registry, e2e_recorder):
    locator, other, call, grant, release = collaboration
    grant()
    first = call(sim_api, "POST", "/lock/acquire", body=locator)
    assert first["acquired"] is True and first["lock"]["holder_user_id"] == sim_api.staff_id
    again = call(sim_api, "POST", "/lock/acquire", body=locator)
    assert again["lock"]["id"] == first["lock"]["id"]
    assert call(other, "POST", "/lock/acquire", body=locator)["acquired"] is False
    _, denied = other.request("POST", C + "/lock/release", body=locator)
    rejected(denied, 403)
    stolen = call(other, "POST", "/lock/steal", body=locator)
    resource_registry.register("stolen Bot lock", locator["bot_id"], lambda: release(other))
    assert stolen["stolen"] is True and stolen["lock"]["holder_user_id"] == other.staff_id
    info = call(sim_api, "GET", "/lock/info", query=locator)
    assert info["locked"] is True and info["lock"]["holder_user_id"] == other.staff_id
    release(other)
    assert call(sim_api, "GET", "/lock/info", query=locator)["locked"] is False
    e2e_recorder.expect("steal previous holder", stolen["previous_holder"], sim_api.staff_id)


@e2e_case(
    id="BACKEND-LEGACY-COLLAB-005", layer="simulator",
    suite="backend-legacy-collaborators", state="ready",
    covers=["POST /api/bot/collaborator/session-lock/acquire", "POST /api/bot/collaborator/session-lock/release",
            "POST /api/bot/collaborator/session-lock/steal", "GET /api/bot/collaborator/session-lock/info"],
    summary="Session lock contention and stealing flip ownership without affecting another session or Bot lock",
)
def test_live_session_locks(collaboration, sim_api, resource_registry, e2e_recorder):
    locator, other, call, grant, release = collaboration
    grant()
    keys = [{**locator, "session_id": sim_api.run_id + suffix} for suffix in ("-a", "-b")]
    for key in keys:
        session = key["session_id"]
        resource_registry.register("session lock", session, lambda sid=session: release(sim_api, sid))
        result = call(sim_api, "POST", "/session-lock/acquire", body=key)
        assert result["acquired"] is True and result["lock"]["holder_user_id"] == sim_api.staff_id
    first = call(sim_api, "POST", "/session-lock/acquire", body=keys[0])
    assert first["acquired"] is True
    assert call(other, "POST", "/session-lock/acquire", body=keys[0])["acquired"] is False
    assert call(other, "GET", "/session-lock/info", query=keys[0])["is_mine"] is False
    _, denied = other.request("POST", C + "/session-lock/release", body=keys[0])
    rejected(denied, 403)
    stolen = call(other, "POST", "/session-lock/steal", body=keys[0])
    resource_registry.register("stolen session lock", keys[0]["session_id"], lambda: release(other, keys[0]["session_id"]))
    assert stolen["acquired"] is True and stolen["lock"]["holder_user_id"] == other.staff_id
    assert call(other, "GET", "/session-lock/info", query=keys[0])["is_mine"] is True
    assert call(sim_api, "GET", "/session-lock/info", query=keys[0])["is_mine"] is False
    assert call(sim_api, "GET", "/session-lock/info", query=keys[1])["is_mine"] is True
    assert call(sim_api, "GET", "/lock/info", query=locator)["locked"] is False
    for key in keys:
        release(sim_api, key["session_id"])
        info = call(sim_api, "GET", "/session-lock/info", query=key)
        e2e_recorder.expect("session released", info, {"locked": False, "lock": None, "is_mine": False})
