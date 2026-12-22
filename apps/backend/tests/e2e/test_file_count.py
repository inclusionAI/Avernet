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


@e2e_case(
    id="BACKEND-FILE-COUNT-002",
    suite="backend-file-count",
    layer="service-api",
    state="ready",
    covers=["POST /openapi/v1/bots/{bot_id}/publish/precheck"],
    summary="Preflight counts the draft without requiring or exposing a deployment target",
)
def test_publish_precheck(world, signed_api, resource_registry, e2e_recorder):
    from tests.community.factories.file_count import seed_effective_file_count

    seed_effective_file_count(world, timeout_seconds=10.0)
    call, _ = signed_api
    data = call("POST", "/openapi/v1/bots/ignore-bot/publish/precheck", actor="ignore_owner",
                body={"stage": "verify"})
    count, links = data["items"]
    e2e_recorder.expect("effective draft files", count["result"]["file_count"], 4)
    e2e_recorder.expect("precheck status", data["status"], "PASS")
    e2e_recorder.expect("compatible decision", data["decision"], data["status"])
    e2e_recorder.expect("item statuses", [count["status"], links["status"]], ["PASS", "PASS"])
    e2e_recorder.expect("no deployment scan", links["execution_status"], "SKIPPED")
    e2e_recorder.expect("no target disclosure", "target_id" in str(data), False)
