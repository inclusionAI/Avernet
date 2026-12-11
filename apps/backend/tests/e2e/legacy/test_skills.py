"""Legacy skill HTTP contracts; external runtime journeys require live proof."""

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.skill_support import data
from tests.e2e.legacy.skill_support import skill_bot as skill_bot
from tests.e2e.legacy.skill_support import local_package as local_package

S = "/api/skills"
T = "/api/skillsets"
H = "/api/v1/skill-center"


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-001",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/skill-categories",
        "GET /api/skill-categories",
        "GET /api/skill-categories/tree",
        "PUT /api/skill-categories/{}",
        "GET /api/skill-categories/{}/skills",
        "DELETE /api/skill-categories/{}",
    ],
    summary="Create a category hierarchy, reject parent deletion and reconcile soft deletion",
)
def test_categories(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    root = "/api/skill-categories"
    parent, child = "parent-" + owner, "child-" + owner
    for code, parent_code in ((parent, ""), (child, parent)):
        item = data(
            call(
                "POST",
                root,
                body={"code": code, "name": code, "parent_code": parent_code},
            )
        )
        resource_registry.register(
            "category", code, lambda code=code: data(call("DELETE", root + "/" + code))
        )
        assert item["path"] == (
            f"/{parent}/" if code == parent else f"/{parent}/{child}/"
        )
        assert item["level"] == (0 if code == parent else 1)
    call("DELETE", root + "/" + parent, 400)
    renamed = data(call("PUT", root + "/" + child, body={"name": "Renamed"}))
    assert renamed["name"] == "Renamed"
    assert data(call("GET", root + "/" + parent + "/skills")) == []
    tree = data(call("GET", root + "/tree"))
    node = next(row for row in tree if row["code"] == parent)
    assert node["children"][0]["name"] == "Renamed"
    for code in (child, parent):
        assert data(call("DELETE", root + "/" + code))["status"] == 0
    e2e_recorder.expect(
        "deleted categories absent",
        sorted(
            {parent, child}.intersection(row["code"] for row in data(call("GET", root)))
        ),
        [],
    )
    assert parent not in [row["code"] for row in data(call("GET", root + "/tree"))]


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-002",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/skills",
        "GET /api/skills",
        "GET /api/skills/{}",
        "PUT /api/skills/{}",
        "POST /api/skills/{}/risk-tags",
        "POST /api/skills/{}/mcp-dependencies",
        "GET /api/skills/{}/id",
        "DELETE /api/skills/{}",
    ],
    summary="Reject invalid creation and missing asset writes without adding metadata",
)
def test_asset_guards(legacy_signed_api, e2e_recorder, resource_registry):
    call, owner = legacy_signed_api
    before = data(call("GET", S))
    _, invalid = call("POST", S, 422, body={"name": ""})
    assert any("name" in item["loc"] for item in invalid["detail"])
    path = S + "/99999999"
    _, missing = call("GET", path, 500)
    assert (
        missing["detail"]
        == "Skill lookup failed: the identifier '99999999' does not match any existing skill ID or link_name"
    )
    for suffix, body in (
        ("", {"description": "Changed", "user_id": owner}),
        ("/risk-tags", {"risk_tags": [], "user_id": owner}),
        ("/mcp-dependencies", {"mcp_dependencies": [], "user_id": owner}),
    ):
        _, result = call("PUT" if not suffix else "POST", path + suffix, 404, body=body)
        assert result["detail"] == "Skill not found"
    call("GET", S + "/missing/id", 404)
    call("DELETE", path, 404)
    e2e_recorder.expect("no metadata added", data(call("GET", S)), before)


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-003",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skills/{}/members",
        "POST /api/skills/{}/members",
        "POST /api/skills/{}/members/batch",
        "PUT /api/skills/{}/members/{}/role",
        "DELETE /api/skills/{}/members/{}",
    ],
    summary="Reconcile individual and batch membership, role changes and revocation",
)
def test_members(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    path = S + "/uuid-" + owner + "/members"
    users = ["member-" + owner, "batch-" + owner]

    def revoke(user):
        if user in [row["user_id"] for row in data(call("GET", path))]:
            call("DELETE", path + "/" + user)
        assert user not in [row["user_id"] for row in data(call("GET", path))]

    for user in users:
        resource_registry.register("skill member", user, lambda user=user: revoke(user))
    first = data(call("POST", path, body={"user_id": users[0], "role": "member"}))
    assert first["role"] == "member"
    batch = data(
        call(
            "POST",
            path + "/batch",
            body={"members": [{"user_id": users[1], "role": "member"}]},
        )
    )
    assert len(batch["success"]) == 1 and batch["failed"] == []
    assert (
        data(call("PUT", path + "/" + users[0] + "/role", body={"role": "admin"}))[
            "role"
        ]
        == "admin"
    )
    assert {row["user_id"] for row in data(call("GET", path))} == set(users)
    for user in users:
        call("DELETE", path + "/" + user)
    e2e_recorder.expect("members revoked", data(call("GET", path)), [])


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-004",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skill/permission",
        "POST /api/skill/permission/apply",
        "GET /api/skill/set/permission",
        "POST /api/skill/set/permission/apply",
        "GET /api/skill/bot/permission",
        "POST /api/skill/bot/permission/apply",
    ],
    summary="Missing Skill and Bot permissions fail while legacy Set returns an empty dependency projection",
)
def test_permissions(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    for method in ("GET", "POST"):
        kwargs = (
            {"query": {"skill_id": "99999999"}}
            if method == "GET"
            else {"body": {"skill_id": "99999999"}}
        )
        _, result = call(
            method,
            "/api/skill/permission" + ("/apply" if method == "POST" else ""),
            404,
            **kwargs,
        )
        assert result["detail"] == "Skill not found: 99999999"
        kwargs = (
            {"query": {"skill_set_id": "99999999"}}
            if method == "GET"
            else {"body": {"skill_set_id": "99999999"}}
        )
        _, result = call(
            method,
            "/api/skill/set/permission" + ("/apply" if method == "POST" else ""),
            **kwargs,
        )
        assert result["skills"] == {}
        assert result["mcp_summary" if method == "GET" else "apply_results"] == {}
        assert result["authorized" if method == "GET" else "all_authorized"] is True
    for method in ("GET", "POST"):
        path = "/api/skill/bot/permission" + ("/apply" if method == "POST" else "")
        kwargs = (
            {"query": {"bot_id": "missing"}}
            if method == "GET"
            else {"body": {"bot_id": "missing"}}
        )
        _, result = call(method, path, 404, **kwargs)
        e2e_recorder.expect(
            "missing Bot dependencies rejected",
            result["detail"],
            "No skill_set found for bot: missing",
        )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-005",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skill-scan/status",
        "POST /api/skill-scan/daily-task/start",
        "POST /api/skill-scan/daily-task/stop",
        "POST /api/skill-scan/scan/center",
    ],
    summary="Stateless scan scheduling is unavailable and Center scanning is retired",
)
def test_scan_contracts(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    root = "/api/skill-scan"
    _, status = call("GET", root + "/status")
    assert status == {
        "success": True,
        "service_started": True,
        "scheduler_started": False,
        "daily_task_running": False,
        "message": "Service is available for on-demand scans",
    }
    for action in ("start", "stop"):
        _, result = call(
            "POST",
            root + "/daily-task/" + action,
            501,
            body={"git_url": "https://example.test/repository"},
        )
        assert result["detail"] == "Daily task is not supported in stateless mode"
    _, empty = call("POST", root + "/scan/center", 400, body={"skill_uuids": []})
    assert empty["detail"] == "skill_uuids must not be empty"
    _, retired = call(
        "POST", root + "/scan/center", 410, body={"skill_uuids": ["missing"]}
    )
    e2e_recorder.expect(
        "canonical scanner guidance",
        retired["detail"],
        "Use POST /openapi/v1/bots/market/skill-center/sync",
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-006",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=["POST /api/skill-scan/scan/git", "POST /api/skill-scan/scan/skill"],
    summary="Public offline scanner fails deterministically before Git or filesystem access",
)
def test_scanner_unavailable(
    legacy_signed_api, tmp_path, e2e_recorder, resource_registry
):
    call, _ = legacy_signed_api
    source = tmp_path / "SKILL.md"
    source.write_text(
        "---\nname: scan-example\ndescription: Scan example\n---\nExample\n"
    )
    for suffix, body in (
        ("git", {"git_url": "https://example.test/repository"}),
        ("skill", {"skill_path": str(source)}),
    ):
        _, result = call("POST", "/api/skill-scan/scan/" + suffix, 500, body=body)
        e2e_recorder.expect(
            "scanner unavailable " + suffix,
            result["detail"],
            "SkillScanService is not started. Call start() first.",
        )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-007",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/skill-center/sync",
        "GET /api/v1/skill-center/batch-sync",
        "POST /api/v1/skill-center/batch-sync",
        "GET /api/v1/skill-center/batch-sync/status/{}",
        "GET /api/v1/skill-center/batch-sync/report/{}",
        "GET /api/v1/skill-center/batch-delete",
        "POST /api/v1/skill-center/batch-delete",
        "GET /api/v1/skill-center/batch-delete/status/{}",
        "GET /api/v1/skill-center/batch-delete/report/{}",
    ],
    summary="All legacy Center writer and batch routes return exact migration guidance",
)
def test_retired_center(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    for family, detail in (
        ("sync", "Use POST /openapi/v1/bots/market/skill-center/sync"),
        (
            "batch-sync",
            "Legacy batch sync is retired; use POST /openapi/v1/bots/market/skill-center/sync",
        ),
        (
            "batch-delete",
            "Legacy batch delete is retired; remove Skill references and use the governed Skill lifecycle APIs",
        ),
    ):
        operations = (
            [("POST", "")]
            if family == "sync"
            else [
                ("POST", ""),
                ("GET", ""),
                ("GET", "/status/missing"),
                ("GET", "/report/missing"),
            ]
        )
        for method, suffix in operations:
            _, result = call(method, H + "/" + family + suffix, 410)
            e2e_recorder.expect(
                "retired " + method + family + suffix, result["detail"], detail
            )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-008",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "POST /api/v1/skill-center/bootstrap",
        "GET /api/v1/skill-center/sync-categories",
        "POST /api/v1/skill-center/sync-categories",
    ],
    summary="Bootstrap and category sync are idempotent against an empty isolated source",
)
def test_empty_bootstrap(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    for _ in range(2):
        _, result = call("POST", H + "/bootstrap")
        assert result == {"synced": 0, "failed": 0, "skipped": 0, "error": None}
        for method in ("GET", "POST"):
            _, result = call(method, H + "/sync-categories")
            assert result["success"] is True
            assert result.get("created", 0) == 0
    e2e_recorder.expect(
        "no categories created", data(call("GET", "/api/skill-categories")), []
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-009",
    suite="backend-legacy-skills",
    layer="service-api",
    state="ready",
    covers=[
        "GET /api/skills/market/local",
        "GET /api/skills/market/tree",
        "GET /api/skills/market/list",
        "POST /api/skills/market/search",
        "GET /api/skills/market/sync-status",
        "GET /api/skills/market/center/search",
        "GET /api/skills/market/center/tags",
        "POST /api/skills/market/center/{}/install",
    ],
    summary="Reconcile repository aliases, empty offline Center and invalid market ordering",
)
def test_empty_market(legacy_signed_api, e2e_recorder, resource_registry):
    call, _ = legacy_signed_api
    local = data(call("GET", S + "/market/local"))
    listed = data(call("GET", S + "/market/list"))
    assert {row["id"] for row in local} == {row["id"] for row in listed}
    assert all(row["git_path"].startswith("git://") for row in listed)
    assert isinstance(data(call("GET", S + "/market/tree")), list)
    for suffix in ("center/search", "center/tags"):
        assert data(call("GET", S + "/market/" + suffix)) == []
    assert (
        data(
            call(
                "POST",
                S + "/market/search",
                body={"query": "no-such-skill-" + e2e_recorder.case_run_id},
            )
        )
        == []
    )
    _, invalid = call("GET", S + "/market/list", 400, query={"orderby": "invalid"})
    assert invalid["detail"] == "orderby must be 'latest' or 'hotest'"
    _, status = call("GET", S + "/market/sync-status")
    assert status["success"] is True
    _, placeholder = call("POST", S + "/market/center/missing/install")
    e2e_recorder.expect(
        "placeholder install",
        placeholder["message"],
        "技能 missing 安装接口已就绪，完整安装流程后续迭代",
    )
    assert {row["id"] for row in data(call("GET", S + "/market/local"))} == {
        row["id"] for row in local
    }


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-010",
    suite="backend-legacy-skills",
    layer="simulator",
    state="ready",
    covers=[
        "POST /api/skills/upload",
        "GET /api/skills/{}/readme",
        "GET /api/skills/user/my-skills",
    ],
    summary="Upload ZIP and folder packages, read replacement contents and reject corrupt ZIP atomically",
)
def test_upload(
    local_package, legacy_api, legacy_binary_api, e2e_recorder, resource_registry
):
    bot, skill, text, locator = local_package
    sid = skill["id"]
    _, readme = legacy_api("GET", S + "/" + sid + "/readme", query=locator)
    assert readme["success"] is True and readme["data"]["content"] == text
    rows = data(legacy_api("GET", S + "/user/my-skills", query=locator))
    assert sid in [str(row["id"]) for row in rows]
    before = data(legacy_api("GET", S, query=locator))
    result = legacy_binary_api.post(
        S + "/upload",
        params=locator,
        files={"files": ("broken.zip", b"not-a-zip", "application/zip")},
    ).json()
    assert result["success"] is False
    e2e_recorder.expect(
        "bad archive adds no metadata",
        data(legacy_api("GET", S, query=locator)),
        before,
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-011",
    suite="backend-legacy-skills",
    layer="simulator",
    state="ready",
    covers=["GET /api/skills/{}/parameters", "POST /api/skills/{}/parameters"],
    summary="Persist a nonsecret parameter using the same Bot and engine coordinates",
)
def test_parameters(local_package, legacy_api, resource_registry, e2e_recorder):
    _, skill, _, locator = local_package
    path = S + "/" + skill["id"] + "/parameters"
    original = data(legacy_api("GET", path, query=locator))
    resource_registry.register(
        "skill parameters",
        skill["id"],
        lambda: data(
            legacy_api(
                "POST", path, query=locator, body={"parameters": original["parameters"]}
            )
        ),
    )
    data(
        legacy_api(
            "POST", path, query=locator, body={"parameters": {"format": "short"}}
        )
    )
    e2e_recorder.expect(
        "parameter readback",
        data(legacy_api("GET", path, query=locator))["parameters"],
        {"format": "short"},
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-012",
    suite="backend-legacy-skills",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/skills/sync-from-git",
        "POST /api/skills/market/sync",
        "GET /api/skills/market/sync-status",
    ],
    summary="Reconcile fixed Git revision and marketplace sync only in an isolated environment",
)
def test_git_sync(legacy_api, baseline, e2e_recorder, resource_registry):
    # Environment-wide writers require a dedicated source and restoration baseline.
    baseline("SIM_TEST_ISOLATED_SKILL_SYNC")
    _, before = legacy_api("GET", S + "/market/sync-status")

    def reconcile():
        status, after = legacy_api("GET", S + "/market/sync-status")
        assert status == 200 and after["success"] is True
        if after["data"].get("status") != before.get("data", {}).get("status"):
            resync_status, resync = legacy_api("POST", S + "/market/sync")
            assert resync_status == 200 and resync["success"] is True

    resource_registry.register("isolated skill sync baseline", "market-sync", reconcile)
    _, first = legacy_api("POST", S + "/sync-from-git")
    assert first["success"] is True
    _, result = legacy_api("POST", S + "/market/sync")
    assert result["success"] is True and result["data"]["status"] == "completed"
    _, status = legacy_api("GET", S + "/market/sync-status")
    e2e_recorder.expect(
        "completed synchronization", status["data"]["status"], "completed"
    )


@e2e_case(
    id="BACKEND-LEGACY-SKILLS-013",
    suite="backend-legacy-skills",
    layer="simulator",
    state="draft",
    covers=[
        "POST /api/skills/{}/publish",
        "POST /api/skills/{}/publish/upgrade",
        "GET /api/skills/{}/publish/status",
        "GET /api/skills/{}/versions",
        "GET /api/skills/{}/versions/{}/download-url",
        "GET /api/skills/{}/file-structure",
        "GET /api/skills/{}/file-content",
    ],
    summary="Publish two Center versions and compare package bytes with file projections",
)
def test_publication(legacy_api, baseline, e2e_recorder, resource_registry):
    sid = baseline("SIM_TEST_DISPOSABLE_CENTER_SKILL_ID")
    path = S + "/" + sid

    def cleanup_disposable_skill():
        del_status, del_payload = legacy_api("DELETE", path)
        assert del_status == 200 and del_payload["success"] is True
        read_status, missing = legacy_api("GET", path)
        assert read_status in (404, 500) and "not found" in str(missing).lower()

    resource_registry.register("disposable center skill", sid, cleanup_disposable_skill)
    for suffix in ("/publish", "/publish/upgrade"):
        status, result = legacy_api("POST", path + suffix)
        assert status == 200 and result["success"] is True
    for suffix in (
        "/publish/status",
        "/versions",
        "/versions/1/download-url",
        "/file-structure",
        "/file-content",
    ):
        status, result = legacy_api(
            "GET", path + suffix, query={"filePath": "SKILL.md"}
        )
        e2e_recorder.expect("published projection " + suffix, status, 200)
        assert result["success"] is True
