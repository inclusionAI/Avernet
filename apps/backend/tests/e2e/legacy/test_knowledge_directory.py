"""Legacy knowledge admission, directory persistence and caller boundaries."""

from urllib.parse import quote

import pytest

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.publication_support import http_publication  # noqa: F401
from tests.e2e.legacy.bot_support import checked, rejected

K = "/api/knowledge/spaces/{space_id}/knowledge-bases"
E = "/api/v1/expert-chats"
U = "/api/v1/user"


def gated(call, method, path, **kwargs):
    status, row = call(method, path, 503, **kwargs)
    assert status == 503
    assert row == {"detail": {"code": "KNOWLEDGE_INTEGRATION_UNAVAILABLE"}}


@pytest.fixture
def asgi_environment(asgi_environment, tmp_path, request):
    """Boot one case with real YAML configuration; leave every provider intact."""
    meta = request.node.get_closest_marker("e2e_case").kwargs["meta"]
    if meta.id not in {"BACKEND-LEGACY-KNOWLEDGE-001", "BACKEND-LEGACY-KNOWLEDGE-003"}:
        yield
        return
    import os
    from pathlib import Path
    import yaml
    from agentclaw.community.di import DeployProfile
    from agentclaw.community.di.config_bootstrap import register_config_provider

    source = Path(__file__).resolve().parents[3] / "src/agentclaw/community/configs"
    directory = tmp_path / "configs"
    directory.mkdir()
    (directory / "application.yaml").write_bytes(
        (source / "application.yaml").read_bytes()
    )
    overlay = yaml.safe_load((source / "application-test.yaml").read_text())
    overlay["user_config"]["knowledge_management"] = {
        "enabled": True,
        "space_tenant": "teamclaw",
    }
    overlay["user_config"]["knowledge_integration"] = {"enabled": True}
    (directory / "application-test.yaml").write_text(yaml.safe_dump(overlay))
    previous = Path.cwd()
    try:
        os.chdir(tmp_path)
        register_config_provider(DeployProfile.TEST)
        yield
    finally:
        os.chdir(previous)
        register_config_provider(DeployProfile.TEST)


def knowledge_space(signed_api, resource_registry):
    modern, owner = signed_api
    sid = modern(
        "POST",
        "/openapi/v1/bots/spaces/create",
        201,
        body={"space_name": owner, "skipSC": True},
    )["space_id"]

    def remove():
        modern("DELETE", f"/openapi/v1/bots/spaces/{sid}")
        modern("GET", f"/openapi/v1/bots/spaces/{sid}/members", 404)

    resource_registry.register("knowledge scope Space", str(sid), remove)
    return K.format(space_id=sid)


@e2e_case(
    id="BACKEND-LEGACY-KNOWLEDGE-001",
    suite="backend-legacy-knowledge",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases",
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/catalog-detail",
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/bot-candidates",
        "POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/bot-authorization-states",
        "PUT /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/bot-authorizations/{bot_id}",
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/auto-authorization",
        "PUT /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/auto-authorization",
    ],
    summary="Enable real knowledge management configuration and separate Space authorization, unavailable catalog sync and unavailable native provider",
)
def test_knowledge_catalog_gate(
    legacy_signed_api, signed_api, resource_registry, e2e_recorder
):
    call, owner = legacy_signed_api
    root = knowledge_space(signed_api, resource_registry)
    commands = [
        ("GET", "", None),
        ("GET", "/kb/catalog-detail", None),
        ("GET", "/kb/bot-candidates", None),
        (
            "POST",
            "/kb/bot-authorization-states",
            {"targets": [{"bot_id": owner, "owner_id": owner}]},
        ),
        (
            "PUT",
            "/kb/bot-authorizations/" + owner,
            {"target_owner_id": owner, "granted": True, "expected_revision": 0},
        ),
        ("GET", "/kb/auto-authorization", None),
        (
            "PUT",
            "/kb/auto-authorization",
            {"enabled": True, "expected_revision": 0, "operation_id": "e2e"},
        ),
    ]
    for method, suffix, body in commands:
        row = call(method, root + suffix, 403, actor="foreign-" + owner, body=body)[1]
        assert row == {"detail": {"code": "SPACE_MEMBER_REQUIRED"}}
    page = call("GET", root, 503)[1]
    e2e_recorder.expect(
        "unconnected catalog sync is explicit",
        page,
        {"detail": {"code": "SPACE_SYNC_UNAVAILABLE"}},
    )
    for method, suffix, body in commands[1:]:
        row = call(method, root + suffix, 503, body=body)[1]
        assert row == {"detail": {"code": "KNOWLEDGE_DEPENDENCY_UNAVAILABLE"}}
    row = call("GET", root, 400, query={"limit": 1, "page_size": 2})[1]
    assert row == {"detail": {"code": "CONFLICTING_PAGE_SIZE"}}


@e2e_case(
    id="BACKEND-LEGACY-KNOWLEDGE-002",
    suite="backend-legacy-knowledge",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/sources",
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/sources/{source_id}/raw",
        "POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/sources/upload",
        "DELETE /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/sources/{source_id}",
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/yuque/connection",
        "DELETE /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}",
    ],
    summary="Reject content bytes, upload and deletion at the deployed knowledge feature gate",
)
def test_knowledge_content_gate(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    root = K.format(space_id=987654321) + "/kb"
    for method, suffix in (
        ("GET", "/sources"),
        ("GET", "/sources/source/raw"),
        ("DELETE", "/sources/source"),
        ("GET", "/yuque/connection"),
        ("DELETE", ""),
    ):
        gated(call, method, root + suffix)
    gated(
        call,
        "POST",
        root + "/sources/upload",
        files=[("files", ("fixture.txt", b"isolated", "text/plain"))],
    )
    e2e_recorder.expect("content blocked before payload", True, True)


@e2e_case(
    id="BACKEND-LEGACY-KNOWLEDGE-003",
    suite="backend-legacy-knowledge",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/suggested-queries",
        "POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/suggested-queries/refresh",
    ],
    summary="Reject anonymous suggestions and fail closed without a content session provider",
)
def test_suggestion_admission(
    backend_client, legacy_signed_api, signed_api, resource_registry, e2e_recorder
):
    call, _ = legacy_signed_api
    root = knowledge_space(signed_api, resource_registry)
    path = root + f"/{e2e_recorder.case_run_id}/suggested-queries"
    for method, route in (("GET", path), ("POST", path + "/refresh")):
        anonymous = backend_client.request(method, route)
        e2e_recorder.expect(
            f"{method} requires authentication", anonymous.status_code, 401
        )
        # The public test profile has management enabled here but no content session.
        status, payload = call(method, route, 503, include_user_id=False)
        e2e_recorder.expect(
            f"{method} cannot read or enqueue without a provider session",
            (status, payload),
            (503, {"detail": {"code": "KNOWLEDGE_CONTENT_UNAVAILABLE"}}),
        )


def suggestion_payload(response, status, fields, recorder):
    recorder.expect(
        f"HTTP {status} and no-store",
        (response.status_code, response.headers.get("cache-control")),
        (status, "no-store"),
    )
    payload = response.json()
    assert isinstance(payload, dict)
    if "data" in payload:
        assert (
            set(payload) <= {"data", "success"} and payload.get("success", True) is True
        )
        payload = payload["data"]
    assert isinstance(payload, dict) and set(payload) == fields
    return payload


@e2e_case(
    id="BACKEND-LEGACY-KNOWLEDGE-004",
    suite="backend-legacy-knowledge",
    layer="simulator",
    state="draft",
    covers=[
        "GET /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/suggested-queries",
        "POST /api/knowledge/spaces/{space_id}/knowledge-bases/{kb_id}/suggested-queries/refresh",
    ],
    summary="Read scoped suggestions and request refresh without generation inputs; reject nonmembers",
)
def test_live_suggestions(
    simulator_space, sim_api, legacy_binary_api, resource_registry, e2e_recorder
):
    sid, _ = simulator_space
    collection = f"/api/spaces/{sid}/knowledge-bases"
    root = K.format(space_id=sid)
    # Verify admission before allocating a KB. The new space is not synced yet,
    # so probe the nonmember gate, which runs before any catalog lookup.
    outsider = sim_api.clone_as(staff_id="outsider-" + sim_api.run_id)
    status, denial = outsider.request(
        "GET", root + f"/missing-{sim_api.run_id}/suggested-queries"
    )
    if status == 503:
        reason = "Knowledge content integration unavailable"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert status == 403 and denial == {"detail": {"code": "SPACE_MEMBER_REQUIRED"}}
    status, created = sim_api.request(
        "POST",
        collection,
        body={"name": "suggestions-" + sim_api.run_id, "request_id": sim_api.run_id},
    )
    if status == 503:
        reason = "Knowledge provisioning unavailable"
        e2e_recorder.mark_blocked(reason)
        pytest.fail(reason)
    assert status in (200, 202)
    assert created["kb_id"] and created["kb_id"] not in {".", ".."}
    kid = quote(created["kb_id"], safe="")
    detail = f"{collection}/{kid}"
    kb = f"{root}/{kid}"

    def remove():
        status, _ = sim_api.request("DELETE", kb, query={"immediate": "true"})
        assert status in (200, 202, 204)

        def deleted():
            status, _ = sim_api.request("GET", detail)
            return status in (404, 410), status

        sim_api.wait_until(deleted, desc="knowledge base deletion")

    resource_registry.register("suggestion knowledge base", kid, remove)

    def ready():
        status, state = sim_api.request("GET", detail)
        if status == 404:
            return False, status
        assert status == 200 and state["kb_id"] == created["kb_id"]
        assert state["status"] in {"creating", "ready"}
        return state["status"] == "ready", state["status"]

    sim_api.wait_until(ready, desc="knowledge base provisioning")
    path = kb + "/suggested-queries"
    for method, route in (("GET", path), ("POST", path + "/refresh")):
        status, denial = outsider.request(
            method, route, query={"actor_id": sim_api.staff_id}
        )
        e2e_recorder.expect(
            f"{method} denies nonmembers without disclosing content",
            (status, denial == {"detail": {"code": "SPACE_MEMBER_REQUIRED"}}),
            (403, True),
        )

    # Keep the login cookie, but omit even the client's default user_id query.
    legacy_binary_api.params = {}
    read = suggestion_payload(
        legacy_binary_api.get(path), 200, {"questions", "stale"}, e2e_recorder
    )
    questions = read["questions"]
    e2e_recorder.expect(
        "questions are a string array and stale is boolean",
        isinstance(questions, list)
        and all(isinstance(q, str) for q in questions)
        and type(read["stale"]) is bool,
        True,
    )
    refresh = path + "/refresh"
    invalid = legacy_binary_api.post(refresh, json={"prompt": "custom"})
    assert invalid.status_code == 422
    assert any(
        error["loc"] == ["body", "prompt"] and error["type"] == "extra_forbidden"
        for error in invalid.json()["detail"]
    )
    admission = suggestion_payload(
        legacy_binary_api.post(refresh), 202, {"accepted"}, e2e_recorder
    )
    e2e_recorder.expect(
        "refresh reports admission, not generation completion",
        type(admission["accepted"]) is bool,
        True,
    )


@e2e_case(
    id="BACKEND-LEGACY-BOT-KNOWLEDGE-001",
    suite="backend-legacy-bot-knowledge",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/bot-knowledge/{bot_id}",
        "PUT /api/bot-knowledge/{bot_id}/{kb_id}",
    ],
    summary="The test-profile mounted Bot knowledge alias rejects missing Bot scope and invalid revisions",
)
def test_bot_knowledge_mount_boundary(
    resource_registry, legacy_signed_api, e2e_recorder
):
    call, owner = legacy_signed_api
    path = "/api/bot-knowledge/" + owner
    for actor in (owner, "foreign-" + owner):
        row = call("GET", path, 404, actor=actor, query={"owner_id": owner})[1]
        e2e_recorder.expect(
            "missing Bot boundary", row, {"detail": {"code": "BOT_NOT_FOUND"}}
        )
    row = call(
        "PUT",
        path + "/kb",
        404,
        body={"owner_id": owner, "enabled": True, "expected_revision": 0},
    )[1]
    assert row == {"detail": {"code": "BOT_NOT_FOUND"}}
    call(
        "PUT",
        path + "/kb",
        422,
        body={"owner_id": owner, "enabled": True, "expected_revision": -1},
    )


@e2e_case(
    id="BACKEND-LEGACY-ORG-001",
    suite="backend-legacy-org",
    layer="service-api",
    state="ready",
    covers=["GET /api/v1/org/user"],
    summary="A signed caller queries another directory identity; missing principal or filter is rejected",
)
def test_org(resource_registry, signed_api, backend_client, e2e_recorder):
    call, owner = signed_api
    target = "directory-" + owner
    data = call("GET", "/api/v1/org/user", query={"user_id": target})
    e2e_recorder.expect(
        "directory filter is not caller identity", data["user_id"], target
    )
    assert data["username"] is None and data["dept_no"] is None
    call("GET", "/api/v1/org/user", 422, include_user_id=False)
    assert (
        backend_client.get("/api/v1/org/user", params={"user_id": target}).status_code
        == 401
    )


@e2e_case(
    id="BACKEND-LEGACY-USER-001",
    suite="backend-legacy-user",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/v1/user",
        "POST /api/v1/user",
        "GET /api/v1/user/{user_type}/{user_id}",
    ],
    summary="Upsert two isolated directory types, preserve stable IDs and verify absence after snapshot restore",
)
def test_users(
    resource_registry,
    legacy_signed_api,
    backend_client,
    projection_snapshot,
    e2e_recorder,
):
    call, owner = legacy_signed_api
    types = ["p3-one-" + owner, "p3-two-" + owner]

    def absent():
        for kind in types:
            rejected(call("GET", f"{U}/{kind}/{owner}")[1], 404)
            assert checked(call("GET", U, query={"user_type": kind})) == []

    projection_snapshot(owner, absent)
    for kind in types:
        body = {"user_id": owner, "user_type": kind, "status": "1"}
        checked(call("POST", U, body=body))
        first = checked(call("GET", f"{U}/{kind}/{owner}"))
        checked(call("POST", U, body={**body, "status": "0"}))
        row = checked(call("GET", f"{U}/{kind}/{owner}"))
        e2e_recorder.expect(
            "stable ID after upsert",
            (row["id"], row["userType"], row["status"]),
            (first["id"], kind, "0"),
        )
        assert checked(call("GET", U, query={"user_type": kind})) == [row]
    assert (
        backend_client.post(
            U, json={"user_id": owner, "user_type": types[0], "status": "1"}
        ).status_code
        == 401
    )


@e2e_case(
    id="BACKEND-LEGACY-TOKEN-001",
    suite="backend-legacy-token",
    layer="service-api",
    state="ready",
    covers=[
        "OPTIONS /api/v1/token/exchange",
        "POST /api/v1/token/exchange",
        "OPTIONS /api/v1/token/iam",
        "GET /api/v1/token/iam",
    ],
    summary="Verify explicit CORS handlers, local exchange shape and missing IAM cookie without recording credentials",
)
def test_token_boundary(resource_registry, backend_client, e2e_recorder):
    origin = "https://example.test"
    for suffix, method in (("exchange", "POST"), ("iam", "GET")):
        response = backend_client.options(
            "/api/v1/token/" + suffix, headers={"Origin": origin}
        )
        e2e_recorder.expect(
            "explicit preflight " + suffix,
            (
                response.status_code,
                response.headers["access-control-allow-origin"],
                response.headers["access-control-allow-methods"],
                response.headers["access-control-allow-credentials"],
            ),
            (200, origin, method + ", OPTIONS", "true"),
        )
    response = backend_client.post("/api/v1/token/exchange", headers={"Origin": origin})
    assert response.status_code == 200
    payload = response.json()
    e2e_recorder.expect(
        "local exchange field shape", isinstance(payload.get("access_token"), str), True
    )
    response = backend_client.get("/api/v1/token/iam", headers={"Origin": origin})
    assert response.status_code == 400
    assert response.json() == {"success": False, "error": "IAM_TOKEN cookie not found"}
    assert response.headers["access-control-allow-origin"] == origin


@e2e_case(
    id="BACKEND-LEGACY-EXPERT-CHATS-001",
    suite="backend-legacy-expert-chats",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/expert-chats/caller-connection",
        "POST /api/v1/expert-chats/app-caller-connection",
        "GET /api/v1/expert-chats/app-caller-instance/status",
    ],
    summary="Reject foreign caller lookup and Gateway principals at the BaaS-only issuer boundary",
)
def test_expert_caller_guards(resource_registry, legacy_signed_api, e2e_recorder):
    call, owner = legacy_signed_api
    query = {"bot_id": "missing", "owner_id": owner, "user_id": "foreign-" + owner}
    rejected(call("POST", E + "/caller-connection", query=query)[1], 403)
    for method, suffix in (
        ("POST", "/app-caller-connection"),
        ("GET", "/app-caller-instance/status"),
    ):
        row = call(method, E + suffix, 401, query=query)[1]
        e2e_recorder.expect(
            "BaaS issuer required " + suffix,
            "data" not in row or row["data"] is None,
            True,
        )


@e2e_case(
    id="BACKEND-LEGACY-EXPERT-CHATS-002",
    suite="backend-legacy-expert-chats",
    layer="simulator",
    state="ready",
    covers=[
        "GET /api/v1/expert-chats",
        "POST /api/v1/expert-chats",
        "DELETE /api/v1/expert-chats/{bot_id}/{owner_id}",
        "POST /api/v1/expert-chats/{bot_id}/{owner_id}/session",
        "DELETE /api/v1/expert-chats/{bot_id}/{owner_id}/session",
        "GET /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "POST /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "DELETE /api/v1/expert-chats/{bot_id}/{owner_id}/sessions",
        "POST /api/v1/expert-chats/{bot_id}/{owner_id}/sessions/connect",
    ],
    summary="Publish an isolated expert Bot, prove multi-session ownership and remove sessions, chat and runtimes",
)
def test_live_expert_sessions(
    governed_catalog,
    http_publication,  # noqa: F811
    sim_api,
    legacy_api,
    resource_registry,
    e2e_recorder,
):
    import os

    release = http_publication
    card = release.create()
    release.release(card)
    owner = sim_api.staff_id
    bid = release.bot_id
    root = E + f"/{bid}/{owner}"
    keys = set()

    def call(method, path, **kwargs):
        return checked(legacy_api(method, path, **kwargs))

    def remove_chat():
        call("DELETE", root)
        assert bid not in [r["bot_id"] for r in call("GET", E)["items"]]

    resource_registry.register("expert chat", bid, remove_chat)
    created = call("POST", E, body={"bot_id": bid, "owner_id": owner})
    assert created["bot_id"] == bid
    assert bid in [r["bot_id"] for r in call("GET", E)["items"]]

    def remove_sessions():
        for key in keys:
            call("DELETE", root + "/sessions", query={"session_key": key})
            assert (
                call("GET", root + "/sessions", query={"session_key": key})["items"]
                == []
            )
        call("DELETE", root + "/session")

    resource_registry.register("expert sessions", bid, remove_sessions)
    default = call("POST", root + "/session")
    keys.add(default["session_key"])
    new = call("POST", root + "/sessions")
    keys.add(new["session_key"])
    assert new["session_key"] != default["session_key"]
    connected = call(
        "POST", root + "/sessions/connect", body={"session_key": new["session_key"]}
    )
    e2e_recorder.expect(
        "reused selected session",
        (
            connected["session_key"],
            connected["is_new"],
            connected["connection"]["type"],
        ),
        (new["session_key"], False, "baas"),
    )
    rows = call("GET", root + "/sessions", query={"session_key": new["session_key"]})[
        "items"
    ]
    # These display fields are native Adapter metadata (e.g. default/None),
    # not Backend principals. The exact key and foreign-actor guards prove ownership.
    assert [r["id"] for r in rows] == [new["session_key"]]
    foreign = sim_api.clone_as(staff_id=os.environ.get("SIM_OTHER_STAFF_ID", "002"))

    access_root = "/api/bot/collaborator"
    address = {"bot_id": bid, "owner_id": owner}

    def release_edit_lock():
        info = call("GET", access_root + "/lock/info", query=address)
        if info["locked"]:
            assert info["lock"]["holder_user_id"] == owner
            call("POST", access_root + "/lock/release", body=address)
        assert call("GET", access_root + "/lock/info", query=address)["locked"] is False

    resource_registry.register("expert fixture edit lock", bid, release_edit_lock)
    grant = call(
        "POST",
        access_root + "/add",
        body={
            **address,
            "user_id": foreign.staff_id,
            "user_name": "Synthetic second actor",
            "role": "member",
        },
    )

    def remove_grant():
        call("POST", access_root + "/remove", body={"id": grant["id"]})
        rows = call("GET", access_root + "/list", query=address)["collaborators"]
        assert grant["id"] not in [row["id"] for row in rows]

    resource_registry.register(
        "expert fixture member grant", str(grant["id"]), remove_grant
    )

    permission = call(
        "POST",
        access_root + "/check_permission",
        body={**address, "user_id": foreign.staff_id, "required_level": "member"},
    )
    e2e_recorder.expect(
        "second actor has Bot member access", permission["has_permission"], True
    )

    def remove_foreign_chat():
        checked(foreign.request("DELETE", root))
        assert bid not in [
            r["bot_id"] for r in checked(foreign.request("GET", E))["items"]
        ]

    resource_registry.register("second actor expert chat", bid, remove_foreign_chat)
    membership = checked(
        foreign.request("POST", E, body={"bot_id": bid, "owner_id": owner})
    )
    assert membership["user_id"] == foreign.staff_id
    for method, suffix, body, query in (
        ("POST", "/sessions/connect", {"session_key": new["session_key"]}, None),
        ("DELETE", "/sessions", None, {"session_key": new["session_key"]}),
    ):
        status, row = foreign.request(method, root + suffix, body=body, query=query)
        assert status == 200
        rejected(row, 404)
        assert row["message"] == "Session不存在或不属于当前用户"
    after = call("GET", root + "/sessions", query={"session_key": new["session_key"]})[
        "items"
    ]
    e2e_recorder.expect(
        "foreign actor cannot remove owned session",
        [r["id"] for r in after],
        [new["session_key"]],
    )
