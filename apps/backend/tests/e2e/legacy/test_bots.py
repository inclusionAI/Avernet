"""Legacy Bot metadata, isolation and runtime contracts over public HTTP."""

from copy import deepcopy

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked, rejected, track_legacy_bot, track_personal_baas

B = "/api/bots"


@e2e_case(
    id="BACKEND-LEGACY-BOT-001", layer="service-api",
    suite="backend-legacy-bots", state="ready",
    covers=["POST /api/bots", "GET /api/bots/check/name"],
    summary="Invalid names fail before allocation and trimmed names leave no owned Bot",
)
def test_name_guards(legacy_signed_api, resource_registry, e2e_recorder):
    call, _ = legacy_signed_api
    for name in ("", "   ", "bad/name"):
        _, result = call("POST", B, body={"bot_name": name})
        rejected(result, 400)
        e2e_recorder.expect("invalid name has no Bot", result["data"], None)
    name = "unused-" + e2e_recorder.case_run_id
    data = checked(call("GET", B + "/check/name", query={"bot_name": "  " + name + "  "}))
    e2e_recorder.expect("name normalized", data, {"exists": False, "bot_name": name})
    assert checked(call("GET", B + "/by-owner"))["items"] == []


@e2e_case(
    id="BACKEND-LEGACY-BOT-002", layer="service-api",
    suite="backend-legacy-bots", state="ready",
    covers=["GET /api/bots", "GET /api/bots/by-owner",
            "GET /api/bots/by-owner-or-collaborator", "GET /api/bots/by-ids",
            "POST /api/bots/search", "GET /api/bots/search/domain-bots",
            "GET /api/bots/search/by-conditions"],
    summary="Empty inventory preserves pagination, missing IDs and batch bounds",
)
def test_empty_inventory(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    for path, query in (
        (B, {"entity_id": owner, "page": 2, "page_size": 3}),
        (B + "/by-owner", {}), (B + "/by-owner-or-collaborator", {}),
        (B + "/search/domain-bots", {"keyword": owner, "page": 2, "page_size": 3}),
        (B + "/search/by-conditions", {"bot_id": owner, "page": 2, "page_size": 3}),
    ):
        data = checked(call("GET", path, query=query))
        e2e_recorder.expect("empty inventory", (data["total"], data["items"]), (0, []))
        if "page" in data:
            assert data["page"] == query.get("page", 1)
    data = checked(call("POST", B + "/search", body={"key": owner, "page": 2, "page_size": 3}))
    assert data["items"] == [] and data["total"] == 0
    for path in (B, B + "/search/domain-bots", B + "/search/by-conditions"):
        _, invalid = call("GET", path, 422, query={"page": 0})
        assert any("page" in error["loc"] for error in invalid["detail"])
    ids = [f"missing-{i}" for i in range(100)]
    data = checked(call("GET", B + "/by-ids", query={"bot_ids": ",".join(ids + ids)}))
    assert data == {"total": 0, "items": []}
    for value in (" , ", ",".join(ids + ["overflow"])):
        _, invalid = call("GET", B + "/by-ids", query={"bot_ids": value})
        rejected(invalid, 400)


@e2e_case(
    id="BACKEND-LEGACY-BOT-003", layer="service-api",
    suite="backend-legacy-bots", state="ready",
    covers=["GET /api/bots/{bot_id}", "PUT /api/bots/{bot_id}",
            "DELETE /api/bots/{bot_id}", "GET /api/bots/{bot_id}/classification",
            "GET /api/bots/{bot_id}/status", "GET /api/bots/{bot_id}/detail-by-owner",
            "GET /api/bots/{bot_id}/passport"],
    summary="Missing Bot operations expose neither a Bot projection nor Passport material",
)
def test_missing_bot(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    path = B + "/missing-" + e2e_recorder.case_run_id
    for method, suffix in (("GET", ""), ("PUT", ""), ("DELETE", ""),
                           ("GET", "/classification"), ("GET", "/status"),
                           ("GET", "/detail-by-owner"), ("GET", "/passport")):
        status, result = call(method, path + suffix, body={} if method == "PUT" else None,
                              query={"owner_id": owner})
        assert status == 200
        rejected(result, 404)
        e2e_recorder.expect("missing Bot has no projection", result.get("data"), None)
    assert checked(call("GET", B + "/by-owner"))["items"] == []


@e2e_case(
    id="BACKEND-LEGACY-BOT-004", layer="simulator",
    suite="backend-legacy-bots", state="ready",
    covers=["POST /api/bots", "GET /api/bots/{bot_id}", "PUT /api/bots/{bot_id}",
            "PATCH /api/bots/{bot_id}/ext", "DELETE /api/bots/{bot_id}",
            "GET /api/bots/check/name", "GET /api/bots/by-owner", "GET /api/bots/by-ids",
            "GET /api/bots/{bot_id}/classification", "POST /api/bots/search"],
    summary="Disposable legacy Bot metadata CRUD preserves outsider isolation and projections",
)
def test_live_metadata(sim_api, legacy_api, resource_registry, e2e_recorder):
    baas_ids = track_personal_baas(sim_api, resource_registry, e2e_recorder)
    # A default personal Bot makes this the non-first legacy creation branch.
    owned = checked(legacy_api("GET", B + "/by-owner"))["items"]
    if not any(row["bot_type"] == "personal" for row in owned):
        status, _, first_id = sim_api.create_bot_with_manifest(name_prefix="p1c-first")
        baas_ids.add(first_id)
        e2e_recorder.expect("first personal Bot accepted", status, 202)
        e2e_recorder.expect("first personal Bot ready", sim_api.wait_bot_terminal(first_id), "READY")
    name = "p1c-" + sim_api.run_id
    status, envelope = legacy_api("POST", B, body={"bot_name": name, "bot_desc": "P1C original", "engine_type": "openclaw"})
    data = envelope.get("data") or {}
    bot = data.get("bot") or {}
    bot_id = bot.get("bot_id") or data.get("bot_id")
    if bot_id:
        baas_ids.add(bot_id)
        track_legacy_bot(sim_api, resource_registry, bot_id)
    assert status == 200 and envelope.get("success") is True, "legacy create must succeed"
    assert bot_id, "legacy create returns a disposable Bot ID"
    path = B + "/" + bot_id
    query = {"owner_id": sim_api.staff_id}
    e2e_recorder.expect("name collision", checked(legacy_api("GET", B + "/check/name", query={"bot_name": name}))["exists"], True)
    checked(legacy_api("PUT", path, query=query, body={"bot_desc": "P1C updated", "ext": {"p1c_original": sim_api.run_id}}))
    checked(legacy_api("PATCH", path + "/ext", query=query, body={"p1c_merged": True}))
    current = checked(legacy_api("GET", path, query=query))
    assert current["bot_desc"] == "P1C updated"
    assert current["ext"]["p1c_original"] == sim_api.run_id and current["ext"]["p1c_merged"] is True
    outsider = sim_api.clone_as(staff_id="p1c-outsider-" + sim_api.run_id)
    for method in ("GET", "PUT"):
        code, denied = outsider.request(method, path, query=query,
                                        body={"bot_desc": "forbidden"} if method == "PUT" else None)
        assert code in (200, 403, 404)
        assert denied.get("success") is False and denied.get("data") is None
    assert checked(legacy_api("GET", path, query=query))["bot_desc"] == "P1C updated"
    classification = checked(outsider.request("GET", path + "/classification"))
    assert classification["bot_type"] == "personal"
    assert set(classification) <= {"bot_id", "bot_type", "template_type", "active_engine", "entity_id"}
    rows = checked(outsider.request("GET", B + "/by-ids", query={"bot_ids": bot_id}))["items"]
    assert len(rows) == 1 and rows[0]["bot_id"] == bot_id
    assert not ({"ext", "engine_paths", "device_binding", "entity_id", "passport"} & set(rows[0]))
    search = checked(outsider.request("POST", B + "/search", body={"key": name}))["items"]
    projected = [row for row in search if row["bot_id"] == bot_id]
    assert len(projected) == 1
    assert set(projected[0]) <= {"id", "bot_id", "bot_name", "owner_id", "owner_name", "status", "public", "entity_id", "user_role", "bcn_bot_id"}
    checked(legacy_api("DELETE", path, query=query))
    assert sim_api.get_bot(bot_id)[0] == 404
    assert bot_id not in [row["bot_id"] for row in checked(legacy_api("GET", B + "/by-owner"))["items"]]


@e2e_case(
    id="BACKEND-LEGACY-BOT-005", layer="simulator",
    suite="backend-legacy-bots", state="draft",
    covers=["GET /api/bots/{bot_id}/status", "GET /api/bots/{bot_id}/work-dir",
            "GET /api/bots/{bot_id}/config-dir", "GET /api/bots/{bot_id}/engine-config",
            "PUT /api/bots/{bot_id}/engine-config", "POST /api/bots/{bot_id}/restart",
            "POST /api/bots/{bot_id}/data-init"],
    summary="READY Bot engine settings restore exactly and runtime restart and initialization converge",
)
def test_live_runtime(sim_api, legacy_api, resource_registry, e2e_recorder):
    baas_ids = track_personal_baas(sim_api, resource_registry, e2e_recorder)
    status, _, bot_id = sim_api.create_bot_with_manifest(name_prefix="p1c-runtime")
    baas_ids.add(bot_id)
    e2e_recorder.expect("runtime Bot accepted", status, 202)
    e2e_recorder.expect("runtime Bot ready", sim_api.wait_bot_terminal(bot_id), "READY")
    path = B + "/" + bot_id
    query = {"owner_id": sim_api.staff_id}
    assert checked(legacy_api("GET", path + "/status", query=query))["is_ready"] is True
    for suffix in ("/work-dir", "/config-dir"):
        default = checked(legacy_api("GET", path + suffix, query=query))
        explicit = checked(legacy_api("GET", path + suffix, query={**query, "engine_type": "openclaw"}))
        assert default == explicit and isinstance(default, str) and default.startswith("/")
    original = checked(legacy_api("GET", path + "/engine-config", query=query))
    assert isinstance(original, dict)

    def restore():
        checked(legacy_api("PUT", path + "/engine-config", query=query, body=original))
        restored = checked(legacy_api("GET", path + "/engine-config", query=query))
        assert bool(restored == original), "engine config restored exactly"

    resource_registry.register("engine configuration", path, restore)
    update = deepcopy(original)
    update.setdefault("agents", {}).setdefault("defaults", {})["timeoutSeconds"] = 173
    checked(legacy_api("PUT", path + "/engine-config", query=query, body=update))
    read = checked(legacy_api("GET", path + "/engine-config", query=query))
    e2e_recorder.expect("engine setting readback", read.get("agents", {}).get("defaults", {}).get("timeoutSeconds"), 173)
    restore()
    checked(legacy_api("POST", path + "/restart", query=query, body={}))

    def ready():
        data = checked(legacy_api("GET", path + "/status", query=query))
        return data["is_ready"] is True, bool(data["is_ready"])

    assert sim_api.wait_until(ready, timeout=300, desc="legacy restart ready") is True
    result = checked(legacy_api("POST", path + "/data-init", query=query, body={"force": True}))
    assert result["status"] == "in_progress"

    def initialized():
        ext = checked(legacy_api("GET", path, query=query)).get("ext") or {}
        state = ext.get("data_init_status")
        return state in ("completed", "failed"), state

    e2e_recorder.expect("data initialization completed", sim_api.wait_until(initialized, timeout=300, desc="data initialization"), "completed")
