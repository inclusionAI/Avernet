"""File-count consumer contracts against real domain resolution and DI."""

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["draft", "verify", "online"])
async def test_count_current_stage_instances(world, stage):
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.kernel.file_count import FileCountQuery
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from tests.community.factories.publish_ignore import seed_publish_ignore

    seed_publish_ignore(world, stage=stage)
    world.get(DeviceAdapterTransport).set_response("invoke", {
        "success": True, "data": {"path": "/workspace", "file_count": 7, "elapsed_ms": 1},
    })
    service = world.get(FileCountServiceProtocol)
    result = await service.query(
        FileCountQuery("ignore-bot", "ignore_owner", stage, "/workspace", "count-request"),
        "ignore_owner", is_admin=False,
    )
    assert result["success"] is True
    assert result["stage"] == stage
    assert result["results"][0]["file_count"] == 7
    call = world.get(DeviceAdapterTransport).calls_to("invoke")[0]
    assert call.args[0]["device_uuid"] == "replica-a"
    assert call.args[0]["bot_uuid"] == "ignore-runtime"
    assert call.args[1:3] == ("GET", "/api/file/count")
    assert call.kwargs["params"] == {"path": "/workspace", "request_id": "count-request"}


@pytest.mark.asyncio
async def test_count_denies_anonymous(world):
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery

    with pytest.raises(FileCountError, match="permission_denied"):
        await world.get(FileCountServiceProtocol).query(
            FileCountQuery("missing", "entity", "online", "/workspace", "r"),
            "anonymous", is_admin=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("case,error", [("missing", "bot_not_found"), ("denied", "permission_denied"),
                                       ("type", "not_service_bot"), ("stage", "stage_not_bound"),
                                       ("binding", "binding_conflict"), ("provider", "unsupported_provider"),
                                       ("empty", "no_current_instances")])
async def test_domain_failures_do_not_scan(case, error):
    from types import SimpleNamespace
    from unittest.mock import Mock, AsyncMock
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery
    from agentclaw.community.core.bot_collaborator.models import PermissionLevel
    from agentclaw.community.core.runtime_binding.errors import RuntimeBindingResolutionError

    bots = Mock(get_by_id_and_entity=Mock(return_value=None if case == "missing" else {
        "owner_id": "owner", "bot_type": "personal" if case == "type" else "service",
    }))
    permissions = Mock(get_operable_permission_level=Mock(return_value=(
        PermissionLevel.NONE if case == "denied" else PermissionLevel.ADMIN)))
    resolver = Mock(resolve=Mock(return_value=SimpleNamespace(binding_id=1)))
    if case == "stage":
        resolver.resolve.side_effect = RuntimeBindingResolutionError("stage missing")
    bindings = Mock(get_by_id=Mock(return_value=None if case == "binding" else SimpleNamespace(
        id=1, device_provider="unknown" if case == "provider" else "baas", device_id="d")))
    runtime = SimpleNamespace(targets=AsyncMock(return_value=[]), query=AsyncMock())
    service = FileCountService(bots, resolver, bindings, permissions, runtime, "dev")
    with pytest.raises(FileCountError, match=error):
        await service.query(FileCountQuery("bot", "owner", "online", ".", "r"), "actor", is_admin=False)
    runtime.query.assert_not_called()


@pytest.mark.asyncio
async def test_multi_instance_bounded_and_partial_results(world):
    import asyncio
    from typing import Annotated
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.kernel.file_count import FileCountQuery
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from agentclaw.community.plugin_api.http_client import HttpClient, QUALIFIER_BAAS
    from tests.community.factories.publish_ignore import seed_publish_ignore
    from tests.community.framework import http_envelope_response

    seed_publish_ignore(world)
    world.get(Annotated[HttpClient, QUALIFIER_BAAS]).set_response("get", http_envelope_response(
        data=[{"items": [{"uuid": "a"}, {"uuid": "b"}, {"uuid": "c"}]}]))
    active = 0
    maximum = 0
    overlapping = asyncio.Event()
    release = asyncio.Event()

    async def invoke(conn, method, path, **kwargs):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        if active == 2:
            overlapping.set()
        # Connection resolution runs in worker threads; hold requests open
        # until overlap is observed instead of assuming it happens within 10ms.
        try:
            await release.wait()
        finally:
            active -= 1
        if conn["device_uuid"] == "b":
            raise TimeoutError("secret-value")
        return {"success": True, "data": {"path": ".", "file_count": 0, "elapsed_ms": 1}}

    world.get(DeviceAdapterTransport).set_override("invoke", invoke)
    pending = asyncio.create_task(world.get(FileCountServiceProtocol).query(
        FileCountQuery("ignore-bot", "ignore_owner", "online", ".", "r"), "ignore_owner", is_admin=False))
    try:
        await asyncio.wait_for(overlapping.wait(), timeout=15)
        assert active == 2
        release.set()
        result = await asyncio.wait_for(pending, timeout=15)
    finally:
        release.set()
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    assert maximum == 2
    assert result["success"] is False
    assert [r["file_count"] for r in result["results"]] == [0, None, 0]
    assert [r["status"] for r in result["results"]] == ["success", "timeout", "success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("role,is_admin,allowed", [(None, False, False), ("member", False, False),
                                                  ("admin", False, True), (None, True, True)])
async def test_real_management_permission(world, role, is_admin, allowed):
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.core.bot_collaborator.collaborator_service_protocol import CollaboratorServiceProtocol
    from agentclaw.community.kernel.file_count import FileCountQuery, FileCountError
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from tests.community.factories.file_count import seed_file_count
    from tests.community.factories.access import make_staff_user

    seed_file_count(world)
    make_staff_user(world, user_id="count_actor")
    if role:
        world.get(CollaboratorServiceProtocol).add_collaborator(
            "ignore-bot", "ignore_owner", "count_actor", "ignore_owner", role=role, env="dev")
    service = world.get(FileCountServiceProtocol)
    query = FileCountQuery("ignore-bot", "ignore_owner", "draft", "/workspace", "r")
    if allowed:
        result = await service.query(query, "count_actor", is_admin=is_admin)
        assert result["success"] is True
    else:
        with pytest.raises(FileCountError, match="permission_denied"):
            await service.query(query, "count_actor", is_admin=is_admin)
        assert not world.get(DeviceAdapterTransport).calls_to("invoke")


def test_public_protocol_is_owning_core_protocol():
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.core.service_bot.file_count_service_protocol import FileCountServiceProtocol as CoreProtocol
    from agentclaw.community.plugin_api.file_count_runtime import FileCountRuntime
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    assert FileCountServiceProtocol is CoreProtocol
    assert issubclass(HttpFileCountRuntime, FileCountRuntime)


def test_filter_spec_invariants():
    from agentclaw.community.kernel.file_count import (
        FileCountError,
        FileCountFilterSpec,
        MAX_FILTER_RULE_BYTES,
    )

    spec = FileCountFilterSpec()
    assert spec.enabled is False
    assert FileCountFilterSpec(exclude_skills_local=True).enabled is True
    assert FileCountFilterSpec(
        apply_build_ignore=True, ignore_engine_type="openclaw",
    ).enabled is True

    for kwargs, code in [
        ({"ignore_revision": -1}, "invalid_ignore_path"),
        ({"apply_build_ignore": False, "ignore_paths": ("a",)}, "invalid_ignore_path"),
        ({"apply_build_ignore": False, "ignore_revision": 1}, "invalid_ignore_path"),
        ({"apply_build_ignore": False, "ignore_engine_type": "openclaw"}, "invalid_ignore_path"),
        ({"apply_build_ignore": True, "ignore_engine_type": None}, "unsupported_engine"),
        ({"apply_build_ignore": True, "ignore_engine_type": "   "}, "unsupported_engine"),
    ]:
        with pytest.raises(FileCountError, match=code):
            FileCountFilterSpec(**kwargs)

    oversized = tuple(f"workspace/dir_{i:06d}/{'x' * 900}" for i in range(1200))
    assert sum(len(p.encode("utf-8")) + 1 for p in oversized) > MAX_FILTER_RULE_BYTES
    with pytest.raises(FileCountError, match="invalid_ignore_path"):
        FileCountFilterSpec(
            apply_build_ignore=True,
            ignore_paths=oversized,
            ignore_engine_type="openclaw",
        )


@pytest.mark.asyncio
async def test_filtered_count_db_build_ignore_and_orthogonal_modes(world):
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.core.repository.protocols.build_ignore import BuildIgnoreRepositoryProtocol
    from agentclaw.community.kernel.file_count import FileCountQuery
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport
    from tests.community.factories.publish_ignore import seed_publish_ignore

    seed_publish_ignore(world, stage="draft")
    world.get(BotRepository).update_by_owner("ignore-bot", "ignore_owner", {"active_engine": "openclaw"})
    transport = world.get(DeviceAdapterTransport)
    service = world.get(FileCountServiceProtocol)

    # 1. No DB record + apply_build_ignore=True -> empty rules, revision=0, still uses POST.
    transport.set_response("invoke", {
        "success": True,
        "data": {
            "path": "/workspace", "file_count": 9, "elapsed_ms": 2,
            "filters_applied": True, "ignore_rule_count": 0, "exclude_skills_local": True,
        },
    })
    res_empty = await service.query(
        FileCountQuery("ignore-bot", "ignore_owner", "draft", "/workspace", "req-empty",
                       apply_build_ignore=True, exclude_skills_local=True),
        "ignore_owner", is_admin=False,
    )
    assert res_empty["success"] is True
    assert res_empty["apply_build_ignore"] is True
    assert res_empty["exclude_skills_local"] is True
    assert res_empty["ignore_engine_type"] == "openclaw"
    assert res_empty["ignore_revision"] == 0
    assert res_empty["ignore_rule_count"] == 0
    assert res_empty["results"][0]["file_count"] == 9
    call0 = transport.calls_to("invoke")[-1]
    assert call0.args[1:3] == ("POST", "/api/file/count")
    assert call0.kwargs["body"]["ignore_paths"] == []
    assert call0.kwargs["body"]["exclude_skills_local"] is True

    # 2. Seed DB rules (revision=2) -> apply_build_ignore=True & exclude_skills_local=False.
    repo = world.get(BuildIgnoreRepositoryProtocol)
    repo.change(env="dev", entity_id="ignore_owner", bot_id="ignore-bot", engine_type="openclaw",
                operation="add", path="workspace/ignored", modifier="ignore_owner")
    repo.change(env="dev", entity_id="ignore_owner", bot_id="ignore-bot", engine_type="openclaw",
                operation="add", path="workspace/cache", modifier="ignore_owner")
    transport.set_response("invoke", {
        "success": True,
        "data": {
            "path": "/workspace", "file_count": 4, "elapsed_ms": 2,
            "filters_applied": True, "ignore_rule_count": 2, "exclude_skills_local": False,
        },
    })
    res_rules = await service.query(
        FileCountQuery("ignore-bot", "ignore_owner", "draft", "/workspace", "req-rules",
                       apply_build_ignore=True, exclude_skills_local=False),
        "ignore_owner", is_admin=False,
    )
    assert res_rules["success"] is True
    assert res_rules["ignore_revision"] == 2
    assert res_rules["ignore_rule_count"] == 2
    assert res_rules["exclude_skills_local"] is False
    call1 = transport.calls_to("invoke")[-1]
    assert call1.kwargs["body"]["ignore_paths"] == ["workspace/ignored", "workspace/cache"]
    assert call1.kwargs["body"]["exclude_skills_local"] is False

    # 3. exclude_skills_local=True only (apply_build_ignore=False) -> skips DB lookup.
    transport.set_response("invoke", {
        "success": True,
        "data": {
            "path": "/workspace", "file_count": 6, "elapsed_ms": 2,
            "filters_applied": True, "ignore_rule_count": 0, "exclude_skills_local": True,
        },
    })
    res_local_only = await service.query(
        FileCountQuery("ignore-bot", "ignore_owner", "draft", "/workspace", "req-local",
                       apply_build_ignore=False, exclude_skills_local=True),
        "ignore_owner", is_admin=False,
    )
    assert res_local_only["success"] is True
    assert res_local_only["apply_build_ignore"] is False
    assert res_local_only["exclude_skills_local"] is True
    assert res_local_only["ignore_engine_type"] is None
    assert res_local_only["ignore_revision"] == 0
    assert res_local_only["ignore_rule_count"] == 0

    # 4. Default unfiltered query keeps original response keys only and uses GET.
    transport.set_response("invoke", {
        "success": True,
        "data": {"path": "/workspace", "file_count": 10, "elapsed_ms": 1},
    })
    res_legacy = await service.query(
        FileCountQuery("ignore-bot", "ignore_owner", "draft", "/workspace", "req-legacy"),
        "ignore_owner", is_admin=False,
    )
    assert set(res_legacy.keys()) == {"success", "scope", "stage", "path", "request_id", "results"}
    assert transport.calls_to("invoke")[-1].args[1:3] == ("GET", "/api/file/count")


@pytest.mark.asyncio
async def test_permission_checked_before_build_ignore_and_db_error_fails_closed(caplog):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from agentclaw.community.core.bot_collaborator.models import PermissionLevel
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    from agentclaw.community.kernel.build_ignore import BuildIgnoreConfig, MAX_RULE_BYTES
    from agentclaw.community.kernel.file_count import FileCountError, FileCountQuery

    caplog.set_level("INFO")
    bots = Mock(get_by_id_and_entity=Mock(return_value={"owner_id": "owner", "bot_type": "service"}))
    permissions = Mock(get_operable_permission_level=Mock(return_value=PermissionLevel.MEMBER))
    resolver = Mock(resolve=Mock())
    bindings = Mock(get_by_id=Mock())
    runtime = SimpleNamespace(targets=AsyncMock(), query=AsyncMock())
    build_ignore_repo = Mock(get=Mock(side_effect=RuntimeError("password=db-secret-value")))
    sandbox = Mock(resolve=Mock(return_value=Mock(get_build_plan=Mock(return_value=SimpleNamespace(engine_type="openclaw")))))

    service = FileCountService(
        bots, resolver, bindings, permissions, runtime, "dev",
        build_ignore_rules=build_ignore_repo, sandbox_registry=sandbox,
    )
    query = FileCountQuery("bot", "owner", "draft", ".", "req-auth", apply_build_ignore=True, exclude_skills_local=True)

    # Member denied BEFORE reading build_ignore or resolving bindings.
    with pytest.raises(FileCountError, match="permission_denied"):
        await service.query(query, "member-user", is_admin=False)
    build_ignore_repo.get.assert_not_called()
    resolver.resolve.assert_not_called()

    # Admin passes auth -> DB failure fails closed without leaking secret or calling Engine.
    with pytest.raises(RuntimeError):
        await service.query(query, "admin-user", is_admin=True)
    build_ignore_repo.get.assert_called_once()
    resolver.resolve.assert_not_called()
    runtime.query.assert_not_called()
    assert "db-secret-value" not in caplog.text
    assert "backend.file_count.failure" in caplog.text

    # Unwired dependencies -> build_ignore_unavailable.
    unwired = FileCountService(bots, resolver, bindings, permissions, runtime, "dev")
    with pytest.raises(FileCountError, match="build_ignore_unavailable"):
        await unwired.query(query, "admin-user", is_admin=True)

    # Unregistered engine -> unsupported_engine.
    bad_sandbox = Mock(resolve=Mock(side_effect=ValueError("unknown")))
    svc_bad_engine = FileCountService(
        bots, resolver, bindings, permissions, runtime, "dev",
        build_ignore_rules=build_ignore_repo, sandbox_registry=bad_sandbox,
    )
    with pytest.raises(FileCountError, match="unsupported_engine"):
        await svc_bad_engine.query(query, "admin-user", is_admin=True)

    # Corrupted persisted rule -> invalid_ignore_path.
    corrupt_repo = Mock(get=Mock(return_value=BuildIgnoreConfig(paths=("../escape",), revision=1)))
    svc_corrupt = FileCountService(
        bots, resolver, bindings, permissions, runtime, "dev",
        build_ignore_rules=corrupt_repo, sandbox_registry=sandbox,
    )
    with pytest.raises(FileCountError, match="invalid_ignore_path"):
        await svc_corrupt.query(query, "admin-user", is_admin=True)

    # Oversized persisted rules -> invalid_ignore_path.
    oversized = tuple(f"workspace/d_{i:06d}/{'x' * 900}" for i in range(1200))
    assert sum(len(p.encode("utf-8")) + 1 for p in oversized) > MAX_RULE_BYTES
    big_repo = Mock(get=Mock(return_value=BuildIgnoreConfig(paths=oversized, revision=1)))
    svc_big = FileCountService(
        bots, resolver, bindings, permissions, runtime, "dev",
        build_ignore_rules=big_repo, sandbox_registry=sandbox,
    )
    with pytest.raises(FileCountError, match="invalid_ignore_path"):
        await svc_big.query(query, "admin-user", is_admin=True)

    # Teclaw shared provider remains explicitly unsupported.
    teclaw_resolver = Mock(resolve=Mock(return_value=SimpleNamespace(binding_id=9)))
    teclaw_bindings = Mock(get_by_id=Mock(return_value=SimpleNamespace(
        id=9, device_provider="teclaw", device_id="shared-teclaw-instance",
    )))
    ok_repo = Mock(get=Mock(return_value=BuildIgnoreConfig()))
    svc_teclaw = FileCountService(
        bots, teclaw_resolver, teclaw_bindings, permissions, runtime, "dev",
        build_ignore_rules=ok_repo, sandbox_registry=sandbox,
    )
    with pytest.raises(FileCountError, match="unsupported_provider"):
        await svc_teclaw.query(query, "admin-user", is_admin=True)
    runtime.query.assert_not_called()


@pytest.mark.asyncio
async def test_multi_replica_partial_405_unsupported(world):
    from typing import Annotated
    from agentclaw.community.api.file_count_service import FileCountServiceProtocol
    from agentclaw.community.core.repository.protocols.bot import BotRepository
    from agentclaw.community.kernel.file_count import FileCountQuery
    from agentclaw.community.plugin_api.device_adapter_transport import (
        DeviceAdapterHTTPStatusError,
        DeviceAdapterTransport,
    )
    from agentclaw.community.plugin_api.http_client import HttpClient, QUALIFIER_BAAS
    from tests.community.factories.publish_ignore import seed_publish_ignore
    from tests.community.framework import http_envelope_response

    seed_publish_ignore(world, stage="online")
    world.get(BotRepository).update_by_owner("ignore-bot", "ignore_owner", {"active_engine": "openclaw"})
    world.get(Annotated[HttpClient, QUALIFIER_BAAS]).set_response(
        "get",
        http_envelope_response(data=[{"items": [{"uuid": "replica-new"}, {"uuid": "replica-old"}]}]),
    )

    async def invoke(conn, method, endpoint, **kwargs):
        assert method == "POST" and endpoint == "/api/file/count"
        if conn["device_uuid"] == "replica-old":
            raise DeviceAdapterHTTPStatusError(405, '{"detail": "Method Not Allowed"}')
        return {
            "success": True,
            "data": {
                "path": ".", "file_count": 12, "elapsed_ms": 3,
                "filters_applied": True, "ignore_rule_count": 0, "exclude_skills_local": True,
            },
        }

    world.get(DeviceAdapterTransport).set_override("invoke", invoke)
    result = await world.get(FileCountServiceProtocol).query(
        FileCountQuery("ignore-bot", "ignore_owner", "online", ".", "req-mixed",
                       apply_build_ignore=True, exclude_skills_local=True),
        "ignore_owner", is_admin=False,
    )
    assert result["success"] is False
    assert result["results"][0]["status"] == "success"
    assert result["results"][0]["file_count"] == 12
    assert result["results"][1]["status"] == "failed"
    assert result["results"][1]["file_count"] is None
    assert result["results"][1]["error_code"] == "unsupported"
