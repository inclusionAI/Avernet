"""Legacy team administration, knowledge boundaries and real MCP configuration."""

import pytest
from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked

W = "/api/spaces"
M = "/api/mcp"
CODE = "p2c.remote"


@pytest.fixture
def admin(legacy_signed_api):
    call, _ = legacy_signed_api

    def invoke(method, path, status=200, **kwargs):
        return call(method, path, status, actor="100000", **kwargs)

    return invoke


def team(call, registry, name, owner, members=None):
    result = call(
        "POST",
        W + ("/initialize" if members is not None else ""),
        201,
        body={
            "space_name": name,
            "admin_user_id": owner,
            **({"member_user_ids": members} if members is not None else {}),
        },
    )[1]
    assert result["code"] == "OK"
    item = result["data"]
    path = W + "/" + str(item["space"]["id"])

    def remove():
        response = call("GET", path, None, raw=True)
        if response.status_code == 200:
            assert call("POST", path + "/delete-with-members")[1]["code"] == "OK"
        assert call("GET", path, 404)[1]["code"] == "SPACE_NOT_FOUND"

    registry.register("team", path, remove)
    return path, item


@e2e_case(
    id="BACKEND-LEGACY-SPACES-001",
    suite="backend-legacy-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/spaces",
        "GET /api/spaces",
        "GET /api/spaces/{}",
        "POST /api/spaces/{}/update",
        "DELETE /api/spaces/{}",
    ],
    summary="Create, rename and find a team, reject duplicate names and delete only after members leave",
)
def test_team_lifecycle(admin, legacy_signed_api, resource_registry, e2e_recorder):
    _, owner = legacy_signed_api
    name = "p2c-" + owner
    path, item = team(admin, resource_registry, name, owner)
    e2e_recorder.expect(
        "initial counts", (item["member_count"], item["admin_count"]), (1, 1)
    )
    assert (
        admin("POST", W, 409, body={"space_name": name, "admin_user_id": owner})[1][
            "code"
        ]
        == "SPACE_NAME_ALREADY_EXISTS"
    )
    admin("POST", path + "/update", body={"space_name": name + "-renamed"})
    assert admin("GET", path)[1]["data"]["space"]["name"] == name + "-renamed"
    rows = admin("GET", W, query={"keyword": name})[1]["data"]["items"]
    assert len(rows) == 1
    assert admin("DELETE", path, 409)[1]["code"] == "SPACE_HAS_MEMBERS"
    admin("POST", path + "/members/batch-remove", body={"member_user_ids": [owner]})
    assert admin("DELETE", path)[1]["code"] == "OK"
    assert admin("GET", path, 404)[1]["code"] == "SPACE_NOT_FOUND"


@e2e_case(
    id="BACKEND-LEGACY-SPACES-002",
    suite="backend-legacy-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/spaces/initialize",
        "GET /api/spaces/{}/members",
        "POST /api/spaces/{}/members/batch-add",
        "PUT /api/spaces/{}/members/roles",
        "POST /api/spaces/{}/members/batch-remove",
        "POST /api/spaces/{}/delete-with-members",
    ],
    summary="Deduplicate members, atomically change roles, revoke access and cascade delete",
)
def test_team_members(admin, legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    member, second = owner + "-member", owner + "-second"
    path, item = team(admin, resource_registry, owner, owner, [owner, member, member])
    assert (item["member_count"], item["admin_count"]) == (2, 1)

    def roster():
        return {
            row["user_id"]: row["role"]
            for row in admin("GET", path + "/members")[1]["data"]["items"]
        }

    assert roster() == {owner: "ADMIN", member: "MEMBER"}
    admin(
        "POST", path + "/members/batch-add", body={"member_user_ids": [second, second]}
    )
    admin(
        "PUT",
        path + "/members/roles",
        body={"member_user_ids": [member], "role": "ADMIN"},
    )
    before = roster()
    assert before[member] == "ADMIN"
    assert (
        admin(
            "PUT",
            path + "/members/roles",
            409,
            body={"member_user_ids": [member, owner + "-missing"], "role": "MEMBER"},
        )[1]["code"]
        == "SPACE_MEMBERS_NOT_FOUND"
    )
    e2e_recorder.expect("roles atomic", roster(), before)
    assert call("GET", path + "/members", 403)[1]["code"] == "SPACE_ADMIN_REQUIRED"
    admin("POST", path + "/members/batch-remove", body={"member_user_ids": [second]})
    assert second not in roster()
    assert admin("POST", path + "/delete-with-members")[1]["code"] == "OK"
    admin("GET", path, 404)


@e2e_case(
    id="BACKEND-LEGACY-SPACES-003",
    suite="backend-legacy-spaces",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/spaces/{}/knowledge-bases",
        "GET /api/spaces/{}/knowledge-bases/{}",
        "GET /api/spaces/{}/knowledge-bases",
    ],
    summary="Require team membership before resolving the unavailable community knowledge provider",
)
def test_knowledge_boundaries(
    admin, legacy_signed_api, resource_registry, e2e_recorder
):
    call, owner = legacy_signed_api
    path, _ = team(admin, resource_registry, owner, owner)
    for actor, status, code in (
        (owner + "-outsider", 403, "SPACE_MEMBER_REQUIRED"),
        (owner, 503, "SPACE_SYNC_UNAVAILABLE"),
    ):
        for method, suffix in (("POST", ""), ("GET", ""), ("GET", "/absent")):
            _, payload = call(
                method,
                path + "/knowledge-bases" + suffix,
                status,
                actor=actor,
                body={"name": "Isolated KB", "request_id": owner}
                if method == "POST"
                else None,
            )
            e2e_recorder.expect("knowledge boundary", payload["detail"]["code"], code)
    for method, suffix in (("POST", ""), ("GET", ""), ("GET", "/absent")):
        _, payload = call(
            method,
            W + "/999999999/knowledge-bases" + suffix,
            404,
            body={"name": "Missing", "request_id": owner} if method == "POST" else None,
        )
        assert payload["detail"]["code"] == "RESOURCE_NOT_FOUND"


@e2e_case(
    id="BACKEND-LEGACY-MCP-001",
    suite="backend-legacy-mcp",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/mcp/market/list",
        "GET /api/mcp/market/detail",
        "GET /api/mcp/market/permission",
        "POST /api/mcp/market/permission/apply",
        "GET /api/mcp/tenants",
    ],
    summary="Reconcile an isolated catalog, filter networks and apply permission as the authenticated actor",
)
def test_mcp_catalog(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    listed = checked(call("GET", M + "/market/list", query={"search_key": CODE}))
    detail = checked(call("GET", M + "/market/detail", query={"server_code": CODE}))
    assert [row["serverCode"] for row in listed] == [detail["serverCode"]] == [CODE]
    assert "extInfo" not in detail["tools"][0]["inputSchema"]["properties"]
    assert (
        checked(call("GET", M + "/market/list", query={"network_types": ["INVALID"]}))
        == []
    )
    call("GET", M + "/market/detail", 404, query={"server_code": "missing"})
    tenants = checked(call("GET", M + "/tenants", query={"tenant_code": "default"}))
    assert [row["code"] for row in tenants] == ["default"]
    permission = call(
        "GET", M + "/market/permission", query={"server_code": CODE, "user_id": owner}
    )[1]
    e2e_recorder.expect("local permission", permission["has_permission"], True)
    applied = call(
        "POST",
        M + "/market/permission/apply",
        body={
            "server_code": CODE,
            "tool_list": ["echo"],
            "reason": "Synthetic permission journey",
        },
    )[1]
    assert applied["success"] is True and applied["server_code"] == CODE


def restore_mcp(call, registry):
    original = checked(call("GET", M + "/config-groups", query={"server_code": CODE}))

    def restore():
        checked(
            call(
                "POST",
                M + "/user/config",
                body={"server_code": CODE, "api_key": "", "headers": {}},
            )
        )
        checked(
            call(
                "POST",
                M + "/config-groups",
                body={
                    **{
                        k: original[k]
                        for k in (
                            "endpoint_env",
                            "transport_protocol",
                            "params",
                            "url_rules",
                        )
                    },
                    "server_code": CODE,
                },
            )
        )
        after = checked(call("GET", M + "/config-groups", query={"server_code": CODE}))
        assert all(
            after[k] == original[k]
            for k in ("params", "url_rules", "endpoint_env", "transport_protocol")
        )
        assert (
            checked(call("GET", M + "/user/config", query={"server_code": CODE}))[
                "has_config"
            ]
            is False
        )

    registry.register("MCP config", CODE, restore)


@e2e_case(
    id="BACKEND-LEGACY-MCP-002",
    suite="backend-legacy-mcp",
    layer="service-api",
    state="ready",
    covers=["GET /api/mcp/user/config", "POST /api/mcp/user/config"],
    summary="Persist synthetic configuration, mask its key and preserve state after invalid writes",
)
def test_mcp_user_config(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    query = {"server_code": CODE}
    before = checked(call("GET", M + "/user/config", query=query))
    assert (before["has_config"], before["endpoint_env"], before["headers"]) == (
        False,
        "PROD",
        {},
    )
    restore_mcp(call, resource_registry)
    value = "synthetic-p2c-key-value"
    written = checked(
        call(
            "POST",
            M + "/user/config",
            body={
                "server_code": CODE,
                "api_key": value,
                "headers": {"X-P2C": "synthetic"},
            },
        )
    )
    e2e_recorder.expect(
        "write masks key and omits headers",
        (
            written["api_key"] == value[:4] + "****" + value[-4:],
            written["headers"] is None,
        ),
        (True, True),
    )
    current = checked(call("GET", M + "/user/config", query=query))
    assert current["api_key"] == written["api_key"] and current["headers"] == {
        "X-P2C": "synthetic"
    }
    other = checked(
        call(
            "GET",
            M + "/user/config",
            actor=owner + "-outsider",
            query={**query, "user_id": owner},
        )
    )
    assert other["has_config"] is False
    call(
        "POST",
        M + "/user/config",
        400,
        body={"server_code": CODE, "endpoint_env": "INVALID"},
    )
    assert checked(call("GET", M + "/user/config", query=query)) == current


@e2e_case(
    id="BACKEND-LEGACY-MCP-003",
    suite="backend-legacy-mcp",
    layer="service-api",
    state="ready",
    covers=["GET /api/mcp/config-groups", "POST /api/mcp/config-groups"],
    summary="Replace explicit user groups, reject overlapping scopes and preserve omitted URL rules",
)
def test_mcp_config_groups(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    restore_mcp(call, resource_registry)
    body = {
        "server_code": CODE,
        "endpoint_env": "PROD",
        "transport_protocol": "STREAMABLE_HTTP",
        "params": [{"key": "X-P2C", "value": "synthetic", "bots": []}],
        "url_rules": [{"url": "https://example.test/mcp", "bots": []}],
    }
    checked(call("POST", M + "/config-groups", body=body))
    original = checked(call("GET", M + "/config-groups", query={"server_code": CODE}))
    assert (
        original["params"] == body["params"]
        and original["url_rules"] == body["url_rules"]
    )
    for params in (
        [*body["params"], {"key": "x-p2c", "value": "duplicate", "bots": []}],
        [{"key": "X-P2C", "value": "foreign", "bots": [owner + "-foreign"]}],
    ):
        call("POST", M + "/config-groups", 400, body={**body, "params": params})
        assert (
            checked(call("GET", M + "/config-groups", query={"server_code": CODE}))[
                "params"
            ]
            == original["params"]
        )
    omitted = {k: v for k, v in body.items() if k != "url_rules"}
    checked(call("POST", M + "/config-groups", body=omitted))
    assert (
        checked(call("GET", M + "/config-groups", query={"server_code": CODE}))[
            "url_rules"
        ]
        == original["url_rules"]
    )
    checked(call("POST", M + "/config-groups", body={**body, "url_rules": []}))
    e2e_recorder.expect(
        "URL rules cleared",
        checked(call("GET", M + "/config-groups", query={"server_code": CODE}))[
            "url_rules"
        ],
        [],
    )


@e2e_case(
    id="BACKEND-LEGACY-SPACES-004",
    suite="backend-legacy-spaces",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/spaces/{}/knowledge-bases",
        "GET /api/spaces/{}/knowledge-bases/{}",
        "GET /api/spaces/{}/knowledge-bases",
    ],
    summary="Create and replay a team knowledge request, reconcile list/detail and revoke membership",
)
def test_live_team_knowledge(sim_api, resource_registry, e2e_recorder):
    import os

    manager_id = os.environ.get("SIM_SPACE_ADMIN_ID", "")
    if not manager_id:
        reason = "SIM_SPACE_ADMIN_ID must name a configured Simulator super-admin"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    manager = sim_api.clone_as(staff_id=manager_id)
    actor = sim_api.clone_as(staff_id="p2c-kb-" + sim_api.run_id)
    status, payload = manager.request(
        "POST",
        W,
        body={"space_name": "p2c-" + sim_api.run_id, "admin_user_id": actor.staff_id},
    )
    assert status == 201 and payload["code"] == "OK"
    sid = str(payload["data"]["space"]["id"])
    path = W + "/" + sid

    def remove_team():
        assert manager.request("POST", path + "/delete-with-members")[0] == 200
        assert manager.request("GET", path)[0] == 404

    resource_registry.register("live knowledge team", sid, remove_team)
    root = path + "/knowledge-bases"
    # Probe synchronizer/Provider before allocating a knowledge base.
    status, payload = actor.request("GET", root)
    if status == 503:
        code = payload.get("detail", {}).get("code", "DEPENDENCY_UNAVAILABLE")
        reason = "Knowledge provider preflight: HTTP 503 " + code
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert status == 200
    handles = []

    def remove_knowledge():
        for kid in handles:
            route = "/api/knowledge/spaces/" + sid + "/knowledge-bases/" + kid
            status, _ = actor.request("DELETE", route, query={"immediate": True})
            assert status in (200, 202, 204)
            status, _ = actor.request("GET", root + "/" + kid)
            assert status in (404, 410)

    resource_registry.register("live knowledge bases", sid, remove_knowledge)
    body = {"name": "P2C knowledge", "request_id": sim_api.run_id}
    status, created = actor.request("POST", root, body=body)
    if status == 503:
        reason = "Knowledge create unavailable: HTTP 503 " + created.get(
            "detail", {}
        ).get("code", "DEPENDENCY_UNAVAILABLE")
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert status in (200, 202)
    kid = str(created["kb_id"])
    handles.append(kid)

    def readable():
        status, detail = actor.request("GET", root + "/" + kid)
        return status == 200 and detail.get("status") == "ready", detail

    detail = sim_api.wait_until(readable, timeout=180, desc="knowledge base readable")
    repeated_status, repeated = actor.request("POST", root, body=body)
    assert repeated_status in (200, 202) and repeated["kb_id"] == kid
    rows = actor.request("GET", root)[1]["knowledge_bases"]
    e2e_recorder.expect(
        "knowledge identity reconciled",
        [row["kb_id"] for row in rows].count(detail["kb_id"]),
        1,
    )

    def restore_membership():
        assert (
            manager.request(
                "POST",
                path + "/members/batch-add",
                body={"member_user_ids": [actor.staff_id]},
            )[0]
            == 200
        )
        status, roster = manager.request("GET", path + "/members")
        assert status == 200 and actor.staff_id in [
            row["user_id"] for row in roster["data"]["items"]
        ]

    resource_registry.register(
        "knowledge actor membership", actor.staff_id, restore_membership
    )
    manager.request(
        "POST",
        path + "/members/batch-remove",
        body={"member_user_ids": [actor.staff_id]},
    )
    assert actor.request("GET", root + "/" + kid)[0] == 403
    # Restore membership before the registered KB deletion runs.
    assert (
        manager.request(
            "POST",
            path + "/members/batch-add",
            body={"member_user_ids": [actor.staff_id]},
        )[0]
        == 200
    )


@e2e_case(
    id="BACKEND-LEGACY-MCP-004",
    suite="backend-legacy-mcp",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/mcp/user/config",
        "GET /api/mcp/user/config",
        "POST /api/mcp/config-groups",
        "GET /api/mcp/config-groups",
    ],
    summary="Project user defaults and case-insensitive Bot overrides, then prove consumer Header digests",
)
def test_live_mcp_headers(sim_api, resource_registry, e2e_recorder):
    import hashlib
    import os

    import httpx
    from tests.e2e.legacy.bot_support import track_personal_baas

    actor = sim_api
    handles = track_personal_baas(actor, resource_registry, e2e_recorder)
    code = os.environ.get("SIM_TEST_MCP_CODE", "p2c." + sim_api.run_id)
    bots = []
    for index in range(2):
        status, _, bot = actor.create_bot_with_manifest(name_prefix=f"p2c-mcp-{index}")
        handles.add(bot)
        assert status == 202
        assert actor.wait_bot_terminal(bot) == "READY"
        bots.append(bot)
    query = {"server_code": code, "user_id": actor.staff_id}

    def call(method, path, body=None):
        return checked(actor.request(method, path, body=body, query=query))

    original = call("GET", M + "/config-groups")
    fields = ("endpoint_env", "transport_protocol", "params", "url_rules")

    def restore():
        # A rejected write may leave the fresh baseline unchanged. Read before
        # restoring so cleanup does not repeat a rejected catalogue-dependent write.
        if call("GET", M + "/user/config")["has_config"]:
            call(
                "POST",
                M + "/user/config",
                {"server_code": code, "api_key": "", "headers": {}},
            )
        current = call("GET", M + "/config-groups")
        if any(current[key] != original[key] for key in fields):
            call(
                "POST",
                M + "/config-groups",
                {"server_code": code, **{key: original[key] for key in fields}},
            )
        after = call("GET", M + "/config-groups")
        assert all(after[key] == original[key] for key in fields)
        assert call("GET", M + "/user/config")["has_config"] is False

    resource_registry.register("live MCP user configuration", actor.staff_id, restore)
    default, override = "p2c-default", "p2c-override"
    call(
        "POST",
        M + "/user/config",
        {"server_code": code, "headers": {"X-P2C": default, "X-P2C-Shared": "shared"}},
    )
    body = {
        "server_code": code,
        "endpoint_env": "PROD",
        "transport_protocol": "STREAMABLE_HTTP",
        "params": [
            {"key": "X-P2C", "value": default, "bots": []},
            {"key": "x-p2c", "value": override, "bots": [bots[0]]},
            {"key": "X-P2C-Shared", "value": "shared", "bots": []},
        ],
        "url_rules": [],
    }
    saved = call("POST", M + "/config-groups", body)
    assert len(saved["params"]) == 3
    outsider = actor.clone_as(staff_id="p2c-outsider-" + sim_api.run_id)
    assert (
        checked(outsider.request("GET", M + "/user/config", query=query))["has_config"]
        is False
    )
    active = []

    def deactivate():
        for bot in active:
            route = f"/openapi/v1/bots/{bot}/mcps/{code}/deactivate"
            assert (
                actor.request("POST", route, query={"user_id": actor.staff_id})[0]
                == 200
            )
            rows = actor.request(
                "GET", f"/openapi/v1/bots/{bot}/mcps", query={"user_id": actor.staff_id}
            )[1]["data"]
            assert code not in [row["server_code"] for row in rows]

    resource_registry.register("live MCP consumers", actor.run_id, deactivate)
    for bot in bots:
        root = f"/openapi/v1/bots/{bot}/mcps/{code}"
        assert (
            actor.request(
                "POST", root + "/activate", query={"user_id": actor.staff_id}
            )[0]
            == 200
        )
        active.append(bot)
        status, projection = actor.request(
            "GET", root + "/config", query={"user_id": actor.staff_id}
        )
        assert status == 200
        assert all(value == "****" for value in projection["data"]["headers"].values())
    probe = os.environ.get("SIM_MCP_HEADER_PROBE_URL", "")
    if not probe:
        reason = "SIM_MCP_HEADER_PROBE_URL must expose actual consumer Header digests; control-plane readback alone is insufficient"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)

    def verify_headers(expected):
        with httpx.Client(timeout=30, trust_env=False) as receiver:
            response = receiver.get(
                probe, params={"bot_ids": ",".join(bots), "run_id": sim_api.run_id}
            )
            assert response.status_code == 200
            received = response.json()["header_digests"]
        e2e_recorder.expect(
            "consumer Header digests",
            {bot: received[bot]["x-p2c"] for bot in bots},
            {
                bot: hashlib.sha256(value.encode()).hexdigest()
                for bot, value in zip(bots, expected)
            },
        )

    verify_headers([override, default])
    body["params"] = [group for group in body["params"] if not group["bots"]]
    call("POST", M + "/config-groups", body)
    verify_headers([default, default])
