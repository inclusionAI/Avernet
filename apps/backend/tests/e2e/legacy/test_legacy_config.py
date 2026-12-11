"""Legacy configuration CRUD and allocation policy through public HTTP only."""

from avernet_e2e.marker import e2e_case
from tests.e2e.legacy.bot_support import checked, rejected

G = "/api/v1/config"
C = "/api/v1/common-config"
D = "/api/v1/bot-common-config"


def track_key(call, registry, category, key):
    address = {"category": category, "config_key": key}
    _, previous = call("POST", G + "/get", body=address)

    def restore():
        if previous["success"]:
            checked(call("POST", G + "/set", body={**address, "config_value": previous["data"]["value"]}))
        else:
            call("POST", G + "/delete", body=address)
        assert call("POST", G + "/get", body=address)[1] == previous

    registry.register("system config", category + "/" + key, restore)
    return address


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-001", suite="backend-legacy-config",
    layer="service-api", state="ready",
    covers=["GET /api/v1/config/categories", "GET /api/v1/config/categories/{}",
            "POST /api/v1/config/categories", "POST /api/v1/config/categories/delete",
            "GET /api/v1/config/list", "POST /api/v1/config/get",
            "POST /api/v1/config/set", "POST /api/v1/config/delete"],
    summary="Create an isolated category, overwrite nested JSON and verify deletion semantics",
)
def test_system_config(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    cat = "p2c-" + owner
    cid = checked(call("POST", G + "/categories", body={"category": cat, "category_name": cat}))["category_id"]

    def remove_category():
        call("POST", G + "/categories/delete", body={"category_id": cid})
        rejected(call("GET", G + f"/categories/{cid}")[1], 40401)
        assert cid not in [row["id"] for row in checked(call("GET", G + "/categories"))]

    resource_registry.register("category", str(cid), remove_category)
    assert checked(call("GET", G + f"/categories/{cid}"))["category"] == cat
    assert cid in [row["id"] for row in checked(call("GET", G + "/categories"))]
    key = track_key(call, resource_registry, cat, "nested")
    ids = []
    for value in ({"items": [1, {"enabled": True}]}, {"items": [2], "label": "updated"}):
        ids.append(checked(call("POST", G + "/set", body={**key, "config_value": value}))["config_id"])
        e2e_recorder.expect("nested JSON roundtrip", checked(call("POST", G + "/get", body=key))["value"], value)
    assert ids[0] == ids[1]
    assert len(checked(call("GET", G + "/list", query={"category": cat}))) == 1
    checked(call("POST", G + "/delete", body=key))
    rejected(call("POST", G + "/get", body=key)[1], 40401)
    assert checked(call("GET", G + "/list", query={"category": cat})) == []


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-002", suite="backend-legacy-config",
    layer="service-api", state="ready",
    covers=["GET /api/v1/config/device/allocation", "POST /api/v1/config/device/allocation/add",
            "POST /api/v1/config/device/allocation/remove", "POST /api/v1/config/device/default-provider",
            "GET /api/v1/config/device/max-devices", "GET /api/v1/config/device/allocation-mode",
            "POST /api/v1/config/device/template-type-provider-map",
            "POST /api/v1/config/device/personal-bot-baas-disable"],
    summary="Exercise allocation policy and restore every original key through HTTP readback",
)
def test_allocation_policy(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    categories = checked(call("GET", G + "/categories"))
    if not any(row["category"] == "device" for row in categories):
        cid = checked(call("POST", G + "/categories", body={"category": "device", "category_name": "Device"}))["category_id"]
        def remove_category():
            checked(call("POST", G + "/categories/delete", body={"category_id": cid}))
            rejected(call("GET", G + f"/categories/{cid}")[1], 40401)
        resource_registry.register("device category", str(cid), remove_category)
    for key in ("arca_users", "baas_users", "default_provider", "template_type_provider_map",
                "personal_bot_baas_disable", "max_devices_per_entity", "allocation_mode"):
        track_key(call, resource_registry, "device", key)
    for provider in ("arca", "baas"):
        body = {"provider": provider, "staff_ids": [owner, owner]}
        assert checked(call("POST", G + "/device/allocation/add", body=body))["added_count"] == 1
        assert checked(call("POST", G + "/device/allocation/add", body=body))["added_count"] == 0
        assert owner in checked(call("GET", G + "/device/allocation"))[provider + "_users"]
        assert checked(call("POST", G + "/device/allocation/remove", body=body))["removed_count"] == 1
        assert checked(call("POST", G + "/device/allocation/remove", body=body))["removed_count"] == 0
    for suffix, body in (("allocation/add", {"provider": "invalid", "staff_ids": [owner]}),
                         ("allocation/remove", {"provider": "invalid", "staff_ids": [owner]}),
                         ("default-provider", {"provider": "invalid"})):
        rejected(call("POST", G + "/device/" + suffix, body=body)[1], 40001)
    checked(call("POST", G + "/device/default-provider", body={"provider": "baas"}))
    checked(call("POST", G + "/device/template-type-provider-map", body={"mapping": {"personalCoding": "baas"}}))
    checked(call("POST", G + "/device/personal-bot-baas-disable", body={"disabled": True}))
    for key, value in (("default_provider", "baas"), ("template_type_provider_map", {"personalCoding": "baas"}),
                       ("personal_bot_baas_disable", True)):
        assert checked(call("POST", G + "/get", body={"category": "device", "config_key": key}))["value"] == value
    for key, value, suffix, field in (("max_devices_per_entity", 7, "max-devices", "max_devices"),
                                      ("allocation_mode", "manual", "allocation-mode", "allocation_mode")):
        checked(call("POST", G + "/set", body={"category": "device", "config_key": key, "config_value": value}))
        e2e_recorder.expect("device policy readback", checked(call("GET", G + "/device/" + suffix))[field], value)


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-003", suite="backend-legacy-config",
    layer="service-api", state="ready",
    covers=["GET /api/v1/common-config/list", "POST /api/v1/common-config/get",
            "POST /api/v1/common-config/value", "POST /api/v1/common-config/create",
            "POST /api/v1/common-config/update", "POST /api/v1/common-config/upsert",
            "POST /api/v1/common-config/delete", "POST /api/v1/common-config/enable",
            "POST /api/v1/common-config/disable"],
    summary="Roundtrip common JSON, toggle visibility and verify ID-stable upsert and deletion",
)
def test_common_config(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    key = {"business_code": owner, "param_code": "nested"}
    body = {**key, "param_name": "Nested", "param_value": {"step": 1}}
    created = checked(call("POST", C + "/create", body=body))
    cid = created["config_id"]

    def remove():
        call("POST", C + "/delete", body={"id": cid})
        rejected(call("POST", C + "/get", body=key)[1], 40401)
        assert checked(call("GET", C + "/list", query={"business_code": owner}))["items"] == []

    resource_registry.register("common config", str(cid), remove)
    for suffix, update in (("update", {"id": cid}), ("upsert", body)):
        value = {"step": suffix}
        result = checked(call("POST", C + "/" + suffix, body={**update, "param_value": value}))
        if suffix == "upsert":
            assert result["config_id"] == cid
        assert checked(call("POST", C + "/get", body=key))["param_value"] == value
    checked(call("POST", C + "/disable", body={"id": cid}))
    assert checked(call("POST", C + "/get", body=key))["enable"] == "0"
    e2e_recorder.expect("disabled fallback", checked(call("POST", C + "/value", body={**key, "default": "fallback"}))["value"], "fallback")
    assert checked(call("POST", C + "/value", body={**key, "only_enabled": False}))["value"] == {"step": "upsert"}
    checked(call("POST", C + "/enable", body={"id": cid}))
    assert checked(call("POST", C + "/value", body=key))["value"] == {"step": "upsert"}
    remove()


@e2e_case(
    id="BACKEND-LEGACY-CONFIG-004", suite="backend-legacy-config",
    layer="service-api", state="ready",
    covers=["GET /api/v1/bot-common-config/list", "POST /api/v1/bot-common-config/get",
            "POST /api/v1/bot-common-config/create", "POST /api/v1/bot-common-config/update",
            "POST /api/v1/bot-common-config/upsert", "POST /api/v1/bot-common-config/batch-upsert",
            "POST /api/v1/bot-common-config/delete"],
    summary="Keep Bot/entity coordinates isolated across update, batch upsert and deletion",
)
def test_bot_common_config(legacy_signed_api, resource_registry, e2e_recorder):
    call, owner = legacy_signed_api
    keys = [{"bot_id": owner + side, "entity_id": owner + side, "config_key": "same"} for side in ("a", "b")]

    def track(key, cid):
        def remove():
            rows = checked(call("GET", D + "/list", query=key))["items"]
            if rows:
                checked(call("POST", D + "/delete", body={"id": cid}))
            call("POST", D + "/get", 404, body=key)
            assert checked(call("GET", D + "/list", query=key))["items"] == []
        resource_registry.register("bot config", str(cid), remove)
        return cid

    ids = [track(key, checked(call("POST", D + "/create", body={**key, "config_value": {"side": i}}))["config_id"]) for i, key in enumerate(keys)]
    checked(call("POST", D + "/update", body={"id": ids[0], "config_value": {"step": 2}}))
    assert checked(call("POST", D + "/upsert", body={**keys[0], "config_value": {"step": 3}}))["config_id"] == ids[0]
    extra = {**keys[0], "config_key": "batch"}
    batch = checked(call("POST", D + "/batch-upsert", body={"items": [
        {**keys[0], "config_value": {"step": 4}}, {**extra, "config_value": [1, True]},
    ]}))["config_ids"]
    track(extra, batch[1])
    assert batch[0] == ids[0]
    e2e_recorder.expect("batch persisted", checked(call("POST", D + "/get", body=keys[0]))["config_value"], {"step": 4})
    assert checked(call("POST", D + "/get", body=extra))["config_value"] == [1, True]
    checked(call("POST", D + "/delete", body={"id": ids[0]}))
    call("POST", D + "/get", 404, body=keys[0])
    assert checked(call("POST", D + "/get", body=keys[1]))["config_value"] == {"side": 1}
