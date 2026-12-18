import pytest

from avernet_e2e.marker import e2e_case


@pytest.fixture
def space(signed_api, resource_registry):
    call, owner = signed_api
    base = "/openapi/v1/bots/spaces"
    item = call(
        "POST", base + "/create", 201, body={"space_name": owner, "skipSC": True}
    )
    path = f"{base}/{item['space_id']}"

    def remove():
        call("DELETE", path)
        call("GET", path + "/members", 404)

    resource_registry.register("space", str(item["space_id"]), remove)
    return call, path, owner


@e2e_case(
    id="BACKEND-SPACE-001",
    suite="backend-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/create",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
        "DELETE /openapi/v1/bots/spaces/{space_id}",
    ],
    summary="Reject an outsider's space deletion and retain the creator's ownership",
)
def test_space_owner_isolation(space, resource_registry, e2e_recorder):
    call, path, owner = space
    call("DELETE", path, 403, actor="outsider-" + e2e_recorder.case_run_id)
    members = call("GET", path + "/members")["items"]
    e2e_recorder.expect(
        "creator survives",
        [(m["user_id"], m["role"], m["is_creator"]) for m in members],
        [(owner, "ADMIN", True)],
    )


@e2e_case(
    id="BACKEND-SPACE-002",
    suite="backend-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/members",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
        "DELETE /openapi/v1/bots/spaces/{space_id}/members/{member_user_id}",
    ],
    summary="Grant team membership and verify removal through the owner roster",
)
def test_membership_revocation(space, resource_registry, e2e_recorder):
    call, path, owner = space
    members = path + "/members"
    member = "member-" + e2e_recorder.case_run_id
    call("POST", members, 201, body={"member_user_id": member})
    rows = call("GET", members)["items"]
    e2e_recorder.expect(
        "granted role", [m["role"] for m in rows if m["user_id"] == member], ["MEMBER"]
    )
    call("DELETE", members + "/" + member)
    rows = call("GET", members)["items"]
    e2e_recorder.expect("only owner remains", [m["user_id"] for m in rows], [owner])


@e2e_case(
    id="BACKEND-SPACE-003",
    suite="backend-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/market-favorites",
        "POST /openapi/v1/bots/spaces/{space_id}/market-favorites/cancel",
        "POST /openapi/v1/bots/spaces/{space_id}/market-favorites/search",
        "POST /openapi/v1/bots/spaces/{space_id}/market-favorites/status",
    ],
    summary="Favorite a marketplace code twice and reconcile search, status and cancellation",
)
def test_space_favorite_lifecycle(space, resource_registry, e2e_recorder):
    call, path, _ = space
    collection = path + "/market-favorites"
    code = "e2e-" + e2e_recorder.case_run_id
    kind = {"market_source": "SKILLCENTER", "target_type": "SKILL"}
    target = {**kind, "target_code": code}
    first = call("POST", collection, body=target)
    repeated = call("POST", collection, body=target)
    e2e_recorder.expect(
        "single favorite",
        (first["changed"], repeated["changed"], repeated["favorite_id"]),
        (True, False, first["favorite_id"]),
    )
    rows = call("POST", collection + "/search", body=kind)["items"]
    e2e_recorder.expect(
        "search finds saved target", [r["target_code"] for r in rows], [code]
    )
    lookup = {**kind, "target_codes": [code]}
    e2e_recorder.expect(
        "status before removal",
        call("POST", collection + "/status", body=lookup)["favorited_target_codes"],
        [code],
    )
    call("POST", collection + "/cancel", body=target)
    e2e_recorder.expect(
        "status after removal",
        call("POST", collection + "/status", body=lookup)["favorited_target_codes"],
        [],
    )


@e2e_case(
    id="BACKEND-SPACE-004",
    suite="backend-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/spaces",
        "PUT /openapi/v1/bots/spaces/{space_id}/members/{member_user_id}/role",
    ],
    summary="Promote a team member and read back the new role as that member",
)
def test_space_role_projection(space, resource_registry, e2e_recorder):
    call, path, _ = space
    member = "member-" + e2e_recorder.case_run_id
    call("POST", path + "/members", 201, body={"member_user_id": member})
    call("PUT", path + "/members/" + member + "/role", body={"role": "ADMIN"})
    rows = call("GET", "/openapi/v1/bots/spaces", actor=member)["items"]
    roles = [
        r["current_user_role"]
        for r in rows
        if str(r["space_id"]) == path.rsplit("/", 1)[1]
    ]
    e2e_recorder.expect("actor sees new role", roles, ["ADMIN"])
    call("DELETE", path + "/members/" + member)


@e2e_case(
    id="BACKEND-SPACE-005",
    suite="backend-spaces",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/spaces",
        "POST /openapi/v1/bots/spaces/personal/initialize",
        "GET /openapi/v1/bots/ceiling",
    ],
    summary="Reinitialize the simulator user's existing personal space without duplicating it or changing quota",
)
def test_existing_personal_space(api, sim_api, e2e_recorder):
    base = "/openapi/v1/bots/spaces"

    def personal():
        return [
            r["space_id"]
            for r in api("GET", base, space_type="PERSONAL", scope="accessible")[
                "items"
            ]
            if r["creator_user_id"] == sim_api.staff_id
        ]

    existing = personal()
    if not existing:
        # Personal space is an owner singleton retained for the lifetime of the
        # disposable Simulator, just like the owner's first Bot.
        first = api("POST", base + "/personal/initialize", body={"skipSC": True})
        existing = personal()
        e2e_recorder.expect(
            "personal space initialized",
            (first["created"], existing),
            (True, [first["space_id"]]),
        )
    quota = api("GET", "/openapi/v1/bots/ceiling")["ceiling"]
    initialized = api("POST", base + "/personal/initialize", body={"skipSC": True})
    e2e_recorder.expect(
        "baseline retained",
        (initialized["created"], existing),
        (False, [initialized["space_id"]]),
    )
    e2e_recorder.expect("same personal spaces", personal(), existing)
    e2e_recorder.expect(
        "unchanged quota", api("GET", "/openapi/v1/bots/ceiling")["ceiling"], quota
    )


@e2e_case(
    id="BACKEND-ORDER-004",
    suite="backend-space-requests",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/spaces/{space_id}/join-requests",
        "GET /openapi/v1/bots/spaces/{space_id}/members",
    ],
    summary="Refuse a team owner's duplicate join request and preserve the original membership",
)
def test_owner_join_preserves_membership(space, resource_registry, e2e_recorder):
    call, path, owner = space
    request_path = path + "/join-requests"
    members = path + "/members"
    before = call("GET", members)["items"]
    e2e_recorder.expect(
        "original creator",
        [(row["user_id"], row["role"], row["is_creator"]) for row in before],
        [(owner, "ADMIN", True)],
    )
    call("POST", request_path, 409, body={"reason": "Already a member"}, expected_code=409203)
    e2e_recorder.expect("membership preserved", call("GET", members)["items"], before)
