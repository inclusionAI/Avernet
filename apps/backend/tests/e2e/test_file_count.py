"""Exercise public counting through real auth, DI, DB and runtime transport."""
from avernet_e2e.marker import e2e_case


@e2e_case(
    id="BACKEND-FILE-COUNT-001",
    suite="backend-file-count",
    layer="service-api",
    state="ready",
    covers=["GET /openapi/v1/bots/{bot_id}/file-count"],
    summary="Count current service files using saved build rules and preserve the local Skills subset",
)
def test_effective_file_count(world, signed_api, resource_registry, e2e_recorder):
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from tests.community.factories.file_count import seed_effective_file_count

    seed_effective_file_count(world)
    call, _ = signed_api
    data = call("GET", "/openapi/v1/bots/ignore-bot/file-count", actor="ignore_owner",
                query={"path": ".", "count_mode": "effective"})
    item, = data["results"]
    e2e_recorder.expect("service count succeeded", data["success"], True)
    e2e_recorder.expect("paired inclusive counts", (item["file_count"], item["skills_local_file_count"]), (4, 2))
    e2e_recorder.expect("complete scan", (item["complete"], item["timed_out"]), (True, False))
    e2e_recorder.expect("rule snapshot", (data["ignore_revision"], data["exclude_local_skills"]), (1, False))
    invoke, = world.get(DeviceAdapterTransport).calls_to("invoke")
    e2e_recorder.expect("saved rules reach real runtime adapter", invoke.kwargs["body"]["paths"], ["workspace/runs"])
    e2e_recorder.expect("target pinned to current replica", invoke.args[0]["device_uuid"], "replica-a")
