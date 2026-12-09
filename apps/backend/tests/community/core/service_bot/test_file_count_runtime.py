"""Runtime boundary rejects malformed results and preserves sibling outcomes."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, {}, {"path": "/workspace", "file_count": True, "elapsed_ms": 0},
                                     {"path": "/workspace", "file_count": -1, "elapsed_ms": 0},
                                     {"path": "/workspace", "file_count": 3, "elapsed_ms": False}])
async def test_malformed_count_is_never_success(data):
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    runtime = HttpFileCountRuntime(
        Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
        SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": data})), Mock(),
    )
    result = await runtime.query(FileCountBinding(1, "baas", "device"), "replica",
                                 FileCountQuery("bot", "owner", "draft", "/workspace", "r"), "owner")
    assert result["status"] == "failed"
    assert result["file_count"] is None
    assert result["error_code"] == "invalid_engine_response"


@pytest.mark.asyncio
@pytest.mark.parametrize("code,status", [(400, "invalid_path"), (403, "path_forbidden"),
                                         (404, "path_not_found"), (408, "scan_timeout"),
                                         (409, "directory_changed"), (503, "busy"),
                                         (501, "unsupported"), (500, "scan_failed")])
async def test_engine_errors_are_safe(code, status, caplog):
    import json
    caplog.set_level("INFO")
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterHTTPStatusError
    response = json.dumps({"detail": {"error_code": status, "token": "secret-value"}})
    runtime = HttpFileCountRuntime(
        Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={"token": "secret-value"}))),
        SimpleNamespace(invoke=AsyncMock(side_effect=DeviceAdapterHTTPStatusError(code, response))), Mock(),
    )
    result = await runtime.query(FileCountBinding(1, "baas", "device"), "replica",
                                 FileCountQuery("bot", "owner", "draft", "/workspace", "r"), "owner")
    assert result["error_code"] == status
    assert result["status"] == ("timeout" if code == 408 else "failed")
    assert result["file_count"] is None
    assert "secret-value" not in caplog.text + str(result)
    assert "backend.file_count.engine_failure" in caplog.text
    records = [r for r in caplog.records if "backend.file_count.engine_" in r.msg]
    assert records
    fields = records[-1].args[-1]
    assert fields["instance_id"] == "replica"
    assert fields["request_id"] == "r"
    assert fields["file_count"] is None
    assert fields["error_code"] == status


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_success_and_timeout(provider, caplog, monkeypatch):
    import asyncio
    import httpx
    caplog.set_level("INFO")
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    deadlines = []
    real_timeout = asyncio.timeout

    def capture_deadline(delay):
        deadlines.append(delay)
        return real_timeout(delay)

    monkeypatch.setattr(asyncio, "timeout", capture_deadline)
    transport = SimpleNamespace(invoke=AsyncMock(return_value={
        "success": True, "data": {"path": "/workspace", "file_count": 0, "skills_local_file_count": 0, "elapsed_ms": 0,
        "timeout_seconds": 2.0, "complete": True, "timed_out": False},
    }))
    http = Mock(get=Mock(return_value=httpx.Response(200, json={
        "success": True, "data": {"path": "/workspace", "file_count": 0, "skills_local_file_count": 0, "elapsed_ms": 0,
        "timeout_seconds": 2.0, "complete": True, "timed_out": False},
    })))
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(
        conn_info={"url": "http://engine", "headers": {"Authorization": "secret-value"}},
    ))), transport, http)
    query = FileCountQuery("bot", "owner", "draft", "/workspace", "r")
    binding = FileCountBinding(1, provider, "device")
    result = await runtime.query(binding, "replica", query, "owner")
    assert result["status"] == "success"
    assert result["file_count"] == 0
    call = transport.invoke.call_args if provider == "baas" else http.get.call_args
    assert call.kwargs["timeout"] == 4.0
    assert deadlines == [4.0]
    transport.invoke.side_effect = TimeoutError("secret-value")
    http.get.side_effect = TimeoutError("secret-value")
    result = await runtime.query(binding, "replica", query, "owner")
    assert result["status"] == "timeout"
    assert result["file_count"] is None
    assert "secret-value" not in caplog.text
    assert "backend.file_count.engine_response" in caplog.text
    assert "backend.file_count.engine_failure" in caplog.text
    records = [r for r in caplog.records if "backend.file_count.engine_" in r.msg]
    assert all((r.args if isinstance(r.args, dict) else r.args[-1])["transport_timeout_seconds"] == 4.0
               for r in records)


@pytest.mark.asyncio
@pytest.mark.parametrize("devices", [[{}], [{"uuid": "a"}, {"uuid": "a"}], None, {},
                                     [123], [{"uuid": True}], [{"uuid": 123}], [{"uuid": []}],
                                     [{"device_uuid": False, "uuid": "a"}]])
async def test_invalid_snapshot_rejected(devices):
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountError
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    runtime = HttpFileCountRuntime(Mock(list_devices_by_bot_uuid=Mock(return_value=devices)), None, None, None)
    with pytest.raises(FileCountError, match="invalid_device_snapshot"):
        await runtime.targets(FileCountBinding(1, "baas", "device"))


def test_recursive_log_redaction():
    from agentclaw.community.kernel.file_count import safe_log_fields
    value = {"path": "/workspace", "nested": [{"Authorization": "secret-value", "apiKey": "secret-value",
             "Cookie": "secret-value", "credential": {"value": "secret-value"}, "sessionId": "secret-value"}]}
    result = safe_log_fields(value)
    assert result["path"] == "/workspace"
    assert "secret-value" not in str(result)
    assert value["nested"][0]["Authorization"] == "secret-value"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
async def test_old_engine_route_is_unsupported(provider):
    import httpx
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterEndpointNotFoundError
    runtime = HttpFileCountRuntime(None, Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(
        conn_info={"url": "http://engine"}))),
        SimpleNamespace(invoke=AsyncMock(side_effect=DeviceAdapterEndpointNotFoundError("not-json secret-value"))),
        Mock(get=Mock(return_value=httpx.Response(404, json={"detail": "Not Found"}))))
    binding = FileCountBinding(1, provider, "device")
    result = await runtime.query(binding, "replica", FileCountQuery("bot", "owner", "draft", ".", "r"), "owner")
    assert result["error_code"] == "unsupported"
    assert result["file_count"] is None
    if provider == "arca":
        assert await runtime.targets(binding) == ["device"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,partial", [("raw", False), ("raw", True), ("effective", False), ("effective", True)])
async def test_scan_budget_and_partial_metadata(mode, partial):
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountPolicy, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    data = {"path": ".", "file_count": 0 if partial else 4, "skills_local_file_count": 0 if partial else 2, "elapsed_ms": 1,
            "timeout_seconds": 0.25, "complete": not partial, "timed_out": partial}
    if mode == "effective":
        data.update(count_mode="effective", rule_source="build_ignore", ignore_revision=3, exclude_local_skills=False)
    transport = SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": data}))
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
                                   transport, Mock())
    query = FileCountQuery("bot", "owner", "draft", ".", "r", mode, timeout_seconds=0.25)
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "a", query, "owner",
                                 FileCountPolicy((), 3) if mode == "effective" else None)
    assert result["status"] == "success"
    assert result["file_count"] == (0 if partial else 4)
    assert result["complete"] is not partial
    assert result["timed_out"] is partial
    assert result["timeout_seconds"] == 0.25
    assert transport.invoke.call_args.kwargs["timeout"] == 2.25
    payload = transport.invoke.call_args.kwargs["params" if mode == "raw" else "body"]
    assert payload["timeout_seconds"] == 0.25


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{}, {"complete": 1, "timed_out": False, "timeout_seconds": 2.0},
    {"complete": True, "timed_out": True, "timeout_seconds": 2.0},
    {"complete": False, "timed_out": False, "timeout_seconds": 2.0},
    {"complete": True, "timed_out": False, "timeout_seconds": True},
    {"complete": True, "timed_out": False, "timeout_seconds": 3.0}])
async def test_partial_metadata_required_and_strict(bad):
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
        SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": {
            "path": ".", "file_count": 2, "skills_local_file_count": 1, "elapsed_ms": 0, **bad,
        }})), Mock())
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "a",
                                 FileCountQuery("bot", "owner", "draft", ".", "r"), "owner")
    assert result["error_code"] == "invalid_engine_response"
    assert result["file_count"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["baas", "arca"])
@pytest.mark.parametrize("mode", ["raw", "effective"])
@pytest.mark.parametrize("total,local,partial", [(4, 2, False), (2, 2, False), (3, 1, True), (0, 0, True)])
async def test_local_skills_subset_is_preserved(provider, mode, total, local, partial, caplog):
    import httpx
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountPolicy, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime

    caplog.set_level("INFO")
    data = {"path": ".", "file_count": total, "skills_local_file_count": local, "elapsed_ms": 1,
            "timeout_seconds": 2.0, "complete": not partial, "timed_out": partial}
    if mode == "effective":
        data.update(count_mode="effective", rule_source="build_ignore", ignore_revision=3, exclude_local_skills=False)
    transport = SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": data}))
    http = Mock(get=Mock(return_value=httpx.Response(200, json={"success": True, "data": data})),
                post=Mock(return_value=httpx.Response(200, json={"success": True, "data": data})))
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(
        conn_info={"url": "http://engine"}))), transport, http)
    result = await runtime.query(FileCountBinding(1, provider, "d"), "a",
        FileCountQuery("bot", "owner", "draft", ".", "local-subset", mode), "owner",
        FileCountPolicy((), 3) if mode == "effective" else None)
    assert result["status"] == "success", result
    assert result["file_count"] == total
    assert result["skills_local_file_count"] == local
    assert result["complete"] is not partial
    assert result["timed_out"] is partial
    response_log = next(record for record in caplog.records
                        if record.getMessage().startswith("backend.file_count.engine_response "))
    assert response_log.args[-1]["skills_local_file_count"] == local
    if mode == "effective":
        call = transport.invoke.call_args if provider == "baas" else http.post.call_args
        assert call.kwargs["body" if provider == "baas" else "json"]["exclude_local_skills"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, True, False, -1, 3, 1.5, "1"])
async def test_invalid_or_missing_local_skills_subset_is_not_zero(value):
    from agentclaw.community.kernel.file_count import FileCountBinding, FileCountQuery
    from agentclaw.community.plugins.community.file_count_runtime import HttpFileCountRuntime

    data = {"path": ".", "file_count": 2, "elapsed_ms": 0,
            "timeout_seconds": 2.0, "complete": True, "timed_out": False}
    if value is not None:
        data["skills_local_file_count"] = value
    runtime = HttpFileCountRuntime(Mock(), Mock(resolve_for_binding_invoke=Mock(return_value=SimpleNamespace(conn_info={}))),
        SimpleNamespace(invoke=AsyncMock(return_value={"success": True, "data": data})), Mock())
    result = await runtime.query(FileCountBinding(1, "baas", "d"), "a",
                                 FileCountQuery("bot", "owner", "draft", ".", "r"), "owner")
    assert result["error_code"] == "invalid_engine_response"
    assert result["file_count"] is None
    assert result["skills_local_file_count"] is None
