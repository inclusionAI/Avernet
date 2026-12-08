"""Seed real current bindings; simulate only external Engine transport."""
from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.build_ignore import (
    BuildIgnoreRepositoryProtocol,
)
from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
from tests.community.factories.publish_ignore import seed_publish_ignore


def seed_file_count(world, *, success=True, stage="draft"):
    seed_publish_ignore(world, stage=stage)
    world.get(DeviceAdapterTransport).set_response("invoke", {
        "success": success,
        "data": {"path": "/workspace", "file_count": 0, "elapsed_ms": 1},
    })


def seed_file_count_filtered(
    world,
    *,
    paths=("workspace/ignored",),
    exclude_skills_local=True,
    success=True,
    stage="draft",
    file_count=5,
    engine_type="openclaw",
):
    seed_publish_ignore(world, stage=stage)
    world.get(BotRepository).update_by_owner("ignore-bot", "ignore_owner", {"active_engine": engine_type})
    repo = world.get(BuildIgnoreRepositoryProtocol)
    for item in paths:
        repo.change(
            env="dev",
            entity_id="ignore_owner",
            bot_id="ignore-bot",
            engine_type=engine_type,
            operation="add",
            path=item,
            modifier="ignore_owner",
        )
    world.get(DeviceAdapterTransport).set_response("invoke", {
        "success": success,
        "data": {
            "path": "/workspace",
            "file_count": file_count,
            "elapsed_ms": 2,
            "filters_applied": True,
            "ignore_rule_count": len(paths),
            "exclude_skills_local": exclude_skills_local,
        },
    })


def assert_file_count_result(response, world):
    result = response.json()["data"]
    calls = world.get(DeviceAdapterTransport).calls_to("invoke")
    assert len(calls) == 1
    assert calls[0].args[0]["device_uuid"] == "replica-a"
    assert calls[0].args[0]["bot_uuid"] == "ignore-runtime"
    assert calls[0].args[1:3] == ("GET", "/api/file/count")
    assert calls[0].kwargs["params"] == {"path": "/workspace", "request_id": result["request_id"]}
    item = result["results"][0]
    assert item["file_count"] == (0 if result["success"] else None)
    assert response.json()["error_code"] == (200 if result["success"] else 502)


def assert_file_count_filtered_result(response, world):
    result = response.json()["data"]
    calls = world.get(DeviceAdapterTransport).calls_to("invoke")
    assert len(calls) == 1
    assert calls[0].args[0]["device_uuid"] == "replica-a"
    assert calls[0].args[0]["bot_uuid"] == "ignore-runtime"
    assert calls[0].args[1:3] == ("POST", "/api/file/count")
    assert calls[0].kwargs["body"] == {
        "path": "/workspace",
        "request_id": result["request_id"],
        "ignore_paths": ["workspace/ignored"],
        "exclude_skills_local": True,
    }
    assert result["apply_build_ignore"] is True
    assert result["exclude_skills_local"] is True
    assert result["ignore_engine_type"] == "openclaw"
    assert result["ignore_revision"] == 1
    assert result["ignore_rule_count"] == 1
    assert result["results"][0]["file_count"] == 5
    assert response.json()["error_code"] == 200
