from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-SKILLCAT-001",
    suite="backend-repository-skill-catalog",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/skills/repository",
        "GET /openapi/v1/bots/skills/repository/tree",
        "GET /openapi/v1/bots/skills/repository/{skill_id}",
        "POST /openapi/v1/bots/skills/repository/sync",
        "POST /openapi/v1/bots/market/skills",
    ],
    summary="Locate a governed Git skill in the tree, detail, and marketplace and refuse anonymous global sync",
)
def test_repository_discovery(governed_catalog, api, sim_api, e2e_recorder):
    import os

    import httpx

    root = "/openapi/v1/bots"
    catalog = root + "/skills/repository"
    skill_id = os.getenv("SIM_TEST_REPOSITORY_SKILL_ID")
    if not skill_id:
        seeds = api("GET", catalog, keyword="quality-check")["items"]
        matches = [r for r in seeds if r["name"] == "quality-check"]
        if not matches:
            e2e_recorder.mark_blocked(
                "Simulator repository requires the quality-check Git fixture"
            )
            raise RuntimeError("Missing governed Git fixture")
        e2e_recorder.expect("unique governed fixture", len(matches), 1)
        skill_id = str(matches[0]["id"])
    detail = api("GET", catalog + "/" + skill_id)
    name = detail["name"]
    hits = api("GET", catalog, keyword=name)["items"]
    e2e_recorder.expect(
        "listed repository record", skill_id in [str(r["id"]) for r in hits], True
    )

    def paths(nodes):
        for node in nodes:
            yield node["path"]
            yield from paths(node["children"])

    e2e_recorder.expect(
        "tree contains skill",
        detail["git_path"].removeprefix("git://").strip("/")
        in set(paths(api("GET", catalog + "/tree"))),
        True,
    )
    market = api("POST", root + "/market/skills", body={"keyword": name})["items"]
    e2e_recorder.expect(
        "discoverable on marketplace", name in [r["name"] for r in market], True
    )
    denied = httpx.post(sim_api.gateway_url + catalog + "/sync", timeout=30)
    e2e_recorder.expect("anonymous sync refused", denied.status_code, 401)
    e2e_recorder.expect(
        "same governed source",
        api("GET", catalog + "/" + skill_id)["git_path"],
        detail["git_path"],
    )


@e2e_case(
    id="BACKEND-SKILLCAT-002",
    suite="backend-external-skill-market",
    layer="simulator",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/market/skill-center/tags",
        "POST /openapi/v1/bots/market/skill-center/skills",
        "POST /openapi/v1/bots/market/skill-center/sync",
        "GET /openapi/v1/bots/skills/{skill_code}/publish/status",
    ],
    summary="Resolve a tagged published marketplace skill and preserve its release after anonymous sync refusal",
)
def test_published_marketplace_skill(api, baseline, sim_api, e2e_recorder):
    import httpx

    root = "/openapi/v1/bots"
    catalog = root + "/market/skill-center"
    code = baseline("SIM_TEST_MARKET_SKILL_CODE", default="yuque-doc-skill")
    tag = baseline("SIM_TEST_MARKET_SKILL_TAG", default="docs")

    def names(nodes):
        for node in nodes:
            yield node["name"]
            yield from names(node.get("children") or [])

    e2e_recorder.expect(
        "known marketplace tag", tag in set(names(api("GET", catalog + "/tags"))), True
    )
    rows = api("POST", catalog + "/skills", body={"keyword": code, "tagList": [tag]})[
        "items"
    ]
    skill = next(r for r in rows if r["skillCode"] == code)
    e2e_recorder.expect("selected tag", tag in skill["tagList"], True)
    status = root + "/skills/" + code + "/publish/status"
    release = api("GET", status)
    e2e_recorder.expect(
        "successful release",
        (release["skillCode"], release["isSuccess"], release["isCompleted"]),
        (code, True, True),
    )
    denied = httpx.post(sim_api.gateway_url + catalog + "/sync", timeout=30)
    e2e_recorder.expect("anonymous synchronization refused", denied.status_code, 401)
    e2e_recorder.expect(
        "same release", api("GET", status)["version"], release["version"]
    )
