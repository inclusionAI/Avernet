"""Build exclusions round-trip through public auth, addressed Bot and real storage."""
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-BUILD-IGNORE-001", suite="backend-build-ignore", layer="service-api", state="ready",
    covers=["POST /openapi/v1/bots/{bot_id}/build-ignore"],
    summary="Add and remove next-build exclusions through the existing rule service",
)
def test_build_ignore_roundtrip(world, signed_api, resource_registry, e2e_recorder):
    from tests.community.factories.build_ignore import BOT, ENTITY, OWNER, seed_build_ignore

    seed_build_ignore(world)
    call, _ = signed_api
    route = f"/openapi/v1/bots/{BOT}/build-ignore"
    legacy = "/api/service-bot/publish/ops/build-ignore"
    path = "workflow/recovery/runtime.sqlite"
    resource_registry.register("build-ignore", route, lambda: call(
        "POST", route, actor=OWNER, body={"operation": "remove", "path": path},
    ))
    for action, changed, revision, paths in [
        ("add", True, 1, [path]), ("add", False, 1, [path]),
        ("remove", True, 2, []), ("remove", False, 2, []),
    ]:
        data = call("POST", route, actor=OWNER, body={"operation": action, "path": path})
        e2e_recorder.expect(f"{action} revision {revision} changed {changed}",
                            (data["changed"], data["revision"], data["paths"]), (changed, revision, paths))
        e2e_recorder.expect("stable entity", data["entity_id"], ENTITY)
        response = call("GET", legacy, actor=OWNER, query={"bot_id": BOT, "entity_id": ENTITY},
                        headers={"x-user-id": OWNER}, raw=True)
        e2e_recorder.expect("legacy reads the same persisted rules", response.json()["data"]["paths"], paths)
    denied = call("POST", route, actor="stranger", query={"entity_id": OWNER},
                  body={"operation": "add", "path": path}, status=404, raw=True)
    e2e_recorder.expect("unrelated user cannot write", denied.json()["code"], 404000)
    legacy_add = call("POST", legacy, actor=OWNER, headers={"x-user-id": OWNER}, raw=True,
                      body={"bot_id": BOT, "entity_id": ENTITY, "operation": "add", "path": path})
    e2e_recorder.expect("legacy change uses the same revision", legacy_add.json()["data"]["revision"], 3)
    removed = call("POST", route, actor=OWNER, body={"operation": "remove", "path": path})
    e2e_recorder.expect("public remove sees the legacy write", (removed["paths"], removed["revision"]), ([], 4))
