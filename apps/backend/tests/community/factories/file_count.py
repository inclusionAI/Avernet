"""Seed real current bindings; simulate only external Engine transport."""
from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
from tests.community.factories.publish_ignore import seed_publish_ignore


def seed_file_count(world, *, success=True, stage="draft"):
    seed_publish_ignore(world, stage=stage)
    world.get(DeviceAdapterTransport).set_response("invoke", {
        "success": success,
        "data": {"path": "/workspace", "file_count": 0, "skills_local_file_count": 0, "elapsed_ms": 1,
                 "timeout_seconds": 2.0, "complete": True, "timed_out": False},
    })


def assert_file_count_result(response, world):
    result = response.json()["data"]
    calls = world.get(DeviceAdapterTransport).calls_to("invoke")
    assert len(calls) == 1
    assert calls[0].args[0]["device_uuid"] == "replica-a"
    assert calls[0].args[0]["bot_uuid"] == "ignore-runtime"
    assert calls[0].args[1:3] == ("GET", "/api/file/count")
    assert calls[0].kwargs["params"] == {"path": "/workspace", "request_id": result["request_id"], "timeout_seconds": 2.0}
    item = result["results"][0]
    assert item["file_count"] == (0 if result["success"] else None)
    assert item["skills_local_file_count"] == (0 if result["success"] else None)
    assert response.json()["error_code"] == (200 if result["success"] else 502)


def seed_effective_file_count(world, *, stale_engine=False, timeout_seconds=2.0):
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.build_ignore import BuildIgnoreRepositoryProtocol

    seed_file_count(world)
    world.get(BotRepository).update_by_owner("ignore-bot", "ignore_owner", {"active_engine": "openclaw"})
    config, _ = world.get(BuildIgnoreRepositoryProtocol).change(
        env="dev", bot_id="ignore-bot", entity_id="ignore_owner", engine_type="openclaw",
        operation="add", path="workspace/runs", modifier="ignore_owner",
    )
    data = {"path": ".", "file_count": 4, "skills_local_file_count": 2, "elapsed_ms": 1,
            "timeout_seconds": timeout_seconds, "complete": True, "timed_out": False}
    if not stale_engine:
        data.update(count_mode="effective", rule_source="build_ignore", ignore_revision=config.revision,
                    exclude_local_skills=False)
    world.get(DeviceAdapterTransport).set_response("invoke", {"success": True, "data": data})


def assert_effective_file_count_result(response, world):
    result = response.json()["data"]
    call, = world.get(DeviceAdapterTransport).calls_to("invoke")
    assert call.args[1:3] == ("POST", "/api/file/count")
    assert call.kwargs["body"] == {
        "path": ".", "request_id": result["request_id"], "count_mode": "effective",
        "paths": ["workspace/runs"], "ignore_revision": 1, "exclude_local_skills": False, "timeout_seconds": 2.0,
    }
    assert result["ignore_revision"] == 1
    assert result["exclude_local_skills"] is False
    item, = result["results"]
    assert item["file_count"] == (4 if result["success"] else None)
    assert item["skills_local_file_count"] == (2 if result["success"] else None)
    if not result["success"]:
        assert item["error_code"] == "invalid_engine_response"
