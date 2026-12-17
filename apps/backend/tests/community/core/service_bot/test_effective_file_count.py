"""Effective counts use one trusted build snapshot and fail closed on stale Engines."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agentclaw.community.kernel.build_ignore import BuildIgnoreConfig
from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime


def effective_data(**overrides):
    return {"path": ".", "file_count": 4, "skills_local_file_count": 2, "elapsed_ms": 1,
            "timeout_seconds": 2.0, "complete": True, "timed_out": False,
            "count_mode": "effective", "rule_source": "build_ignore",
            "ignore_revision": 3, "exclude_local_skills": False, **overrides}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_effective_transport_and_logs(provider, caplog):
    from agentclaw.community.kernel.file_count import FileCountPolicy
    caplog.set_level("INFO")
    data = effective_data()
    transport = SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": data}))
    http = Mock(post=Mock(return_value=httpx.Response(200, json={"success": True, "data": data})))
    resolver = Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={
        "url": "http://engine", "headers": {"Authorization": "private-value"},
    })))
    runtime = HttpFileCountRuntime(Mock(), resolver, transport, http)
    query = FileCountQuery("bot", "entity", "draft", ".", "request", "effective")
    policy = FileCountPolicy(("workspace/runs",), 3)
    result = await runtime.query(FileCountBinding(1, provider, "device"), "replica", query, "actor", policy)
    assert result["file_count"] == 4
    assert result["skills_local_file_count"] == 2
    assert result["ignore_revision"] == 3
    call = transport.invoke.call_args if provider == "baas" else http.post.call_args
    assert call.kwargs["body" if provider == "baas" else "json"] == {"path": ".", "request_id": "request", "count_mode": "effective",
                                   "paths": ["workspace/runs"], "ignore_revision": 3,
                                   "exclude_local_skills": False, "timeout_seconds": 2.0}
    if provider == "baas":
        assert call.args[1:3] == ("POST", "/api/file/count")
    assert "params" not in call.kwargs
    assert "backend.file_count.engine_request" in caplog.text
    assert "backend.file_count.engine_response" in caplog.text
    assert "private-value" not in caplog.text
    assert "workspace/runs" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("override", [{"count_mode": "raw"}, {"ignore_revision": 2},
    {"ignore_revision": True}, {"rule_source": "publish_ignore"}, {"exclude_local_skills": True},
    {"exclude_local_skills": 0}])
async def test_effective_rejects_wrong_metadata(override, caplog):
    from agentclaw.community.kernel.file_count import FileCountPolicy
    caplog.set_level("INFO")
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
        SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": effective_data(**override)})), Mock())
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "replica",
        FileCountQuery("bot", "entity", "draft", ".", "r", "effective"), "actor", FileCountPolicy((), 3))
    assert result["status"] == "failed"
    assert result["file_count"] is None
    assert result["error_code"] == "invalid_engine_response"
    assert "backend.file_count.engine_failure" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_snapshot_read_once_and_failure_never_scans(failure):
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    from agentclaw.community.kernel.file_count import FileCountPolicy
    bots = Mock(get_by_id_and_entity=Mock(return_value={"owner_id": "owner", "bot_type": "service", "active_engine": "openclaw"}))
    bindings = Mock(get_by_id=Mock(return_value=SimpleNamespace(id=2, device_provider="baas", device_id="runtime")))
    runtime = SimpleNamespace(targets=AsyncMock(return_value=["a", "b"]),
        query=AsyncMock(return_value={"status": "success", "file_count": 1}))
    rules = Mock(get=Mock(return_value=BuildIgnoreConfig(("workspace/runs",), 3)))
    registry = Mock()
    registry.resolve.return_value.get_build_plan.return_value.engine_type = "openclaw"
    service = FileCountService(bots, Mock(resolve=Mock(return_value=SimpleNamespace(binding_id=2))),
        bindings, Mock(), runtime, "dev", rules, registry, Mock(return_value=None))
    if failure:
        rules.get.side_effect = RuntimeError("private-value")
        with pytest.raises(RuntimeError):
            await service.query(FileCountQuery("bot", "entity", "draft", ".", "r", "effective"), "owner", is_admin=True)
        runtime.query.assert_not_called()
    else:
        result = await service.query(FileCountQuery("bot", "entity", "draft", ".", "r", "effective"), "owner", is_admin=True)
        assert result["ignore_revision"] == 3
        assert result["count_mode"] == "effective"
        policies = [call.args[4] for call in runtime.query.call_args_list]
        assert policies == [FileCountPolicy(("workspace/runs",), 3)] * 2
        assert policies[0] is policies[1]
        rules.get.assert_called_once_with(env="dev", bot_id="bot", entity_id="entity", engine_type="openclaw")


@pytest.mark.asyncio
async def test_effective_requires_policy_and_rejects_missing_metadata():
    from agentclaw.community.kernel.file_count import FileCountPolicy
    transport = SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": {
        "path": ".", "file_count": 2, "elapsed_ms": 1,
    }}))
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
                                   transport, Mock())
    query = FileCountQuery("bot", "entity", "draft", ".", "r", "effective")
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "a", query, "actor")
    assert result["error_code"] == "invalid_ignore_config"
    transport.invoke.assert_not_called()
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "a", query, "actor", FileCountPolicy((), 0))
    assert result["error_code"] == "invalid_engine_response"
    assert result["file_count"] is None


@pytest.mark.asyncio
async def test_empty_snapshot_uses_default_policy():
    from agentclaw.community.core.service_bot.services.file_count_service import FileCountService
    service = FileCountService(Mock(), Mock(), Mock(), Mock(), Mock(), "dev", Mock(get=Mock(return_value=None)), Mock(), Mock(return_value=None))
    bot = {"active_engine": "openclaw"}
    query = FileCountQuery("bot", "entity", "draft", ".", "r", "effective")
    policy = await service._policy(query, bot)
    assert policy.paths == ()
    assert policy.ignore_revision == 0


@pytest.mark.asyncio
async def test_effective_old_post_method_reports_unsupported():
    from agentclaw.community.kernel.file_count import FileCountPolicy
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(
        conn_info={"url": "http://engine"}))), Mock(),
        Mock(post=Mock(return_value=httpx.Response(405, json={"detail": "Method Not Allowed"}))))
    result = await runtime.query(FileCountBinding(1, "arca", "d"), "a",
        FileCountQuery("bot", "entity", "draft", ".", "r", "effective"), "actor", FileCountPolicy((), 0))
    assert result["error_code"] == "unsupported"
    assert result["file_count"] is None


@pytest.mark.asyncio
async def test_effective_count_crosses_real_device_transport():
    """Catch kwargs rejected by the real adapter instead of permissive AsyncMock."""
    from agentclaw.community.kernel.file_count import FileCountPolicy
    from agentclaw.community.plugins.community.device_adapter_transport import CommunityDeviceAdapterTransport

    baas = Mock(invoke_http=Mock(return_value=httpx.Response(
        200, json={"success": True, "data": effective_data()},
        request=httpx.Request("POST", "http://engine/api/file/count"),
    )))
    transport = CommunityDeviceAdapterTransport(baas)
    resolver = Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(
        conn_info={"binding_id": 1},
    )))
    runtime = HttpFileCountRuntime(baas, resolver, transport, Mock())
    result = await runtime.query(
        FileCountBinding(1, "baas", "device"), "replica",
        FileCountQuery("bot", "entity", "draft", ".", "request", "effective"),
        "actor", FileCountPolicy(("workspace/runs",), 3),
    )
    assert result["status"] == "success"
    assert result["file_count"] == 4
    assert result["skills_local_file_count"] == 2
