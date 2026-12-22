"""Shared BaasDeviceSyncService behavior over an injected transport.

ctor 现在接 transport(strategy pattern,见
docs/superpowers/specs/2026-06-17-baas-transport-bot-type-strategy-design.md)。
业务逻辑(body 拼接、错误处理)完全共享,只通过 dispatcher 注入不同 transport
区分 desktop / cloud baas。

sync_symlinks 必须是 sync — 11 个 call site 不 await(见
docs/superpowers/plans/2026-05-18-fix-baas-device-sync-async-mismatch.md)。
"""
import logging
from unittest.mock import MagicMock, call, patch

import httpx
import pytest


def _conn_info() -> dict:
    return {
        "device_provider": "baas",
        "bind_id": 42,
        "paas_device_id": "BOT-abc",
        "baas_base_url": "https://secbaas-prod.alipay.com",
        "engine_port": 20003,
        "tenant": "team_claw",
        "headers": {"x-proxypass-token": "tok-xyz"},
    }


def _ok_response(*, json_body: dict | None = None) -> httpx.Response:
    return httpx.Response(
        status_code=200,
        json=json_body or {"ok": True},
        request=httpx.Request("POST", "http://fake/"),
    )


def _make_transport(*, response: httpx.Response | None = None, side_effect=None):
    """Build a transport mock with .post / .post_multipart configured."""
    transport = MagicMock()
    if side_effect is not None:
        transport.post.side_effect = side_effect
        transport.post_multipart.side_effect = side_effect
    else:
        resp = response if response is not None else _ok_response()
        transport.post.return_value = resp
        transport.post_multipart.return_value = resp
    return transport


# ── sync_symlinks ────────────────────────────────────────────────────────


def test_sync_symlinks_empty_calls_clean_endpoint_via_transport():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_symlinks([])

    assert result["success"] is True
    transport.post.assert_called_once_with(
        "/api/skills/symlink/clean",
        json={"directories": ["/home/admin/.openclaw/workspace/skills"]},
    )


def test_sync_symlinks_nonempty_calls_bindpath_endpoint_via_transport():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    symlinks = [
        {"source": "./skills-repo/foo", "target": "foo"},
        {"source": "./skills-repo/bar", "target": "bar"},
    ]
    result = plugin.sync_symlinks(symlinks)

    assert result["success"] is True
    transport.post.assert_called_once_with(
        "/api/skills/symlink/bindpath",
        json={"symlinks": symlinks, "clean_target_dir": True},
    )


def test_sync_symlinks_returns_failure_on_http_error():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    err_resp = httpx.Response(
        status_code=500,
        content=b"server error",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_symlinks([{"source": "x", "target": "y"}])

    assert result["success"] is False
    assert "500" in result["message"] or "HTTP" in result["message"]


def test_sync_symlinks_returns_failure_on_request_error():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport(
        side_effect=httpx.RequestError("connection refused")
    )
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_symlinks([])

    assert result["success"] is False
    assert "请求失败" in result["message"] or "connection" in result["message"]


def test_sync_symlinks_retries_transient_http_status_until_success():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    unavailable = httpx.Response(
        status_code=502,
        content=b"engine starting",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport()
    transport.post.side_effect = [unavailable, _ok_response()]
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep:
        result = plugin.sync_symlinks([])

    assert result["success"] is True
    assert transport.post.call_count == 2
    sleep.assert_called_once_with(1)


def test_sync_symlinks_does_not_retry_non_transient_http_status():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    bad_request = httpx.Response(
        status_code=400,
        content=b"invalid request",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=bad_request)
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep:
        result = plugin.sync_symlinks([])

    assert result["success"] is False
    transport.post.assert_called_once()
    sleep.assert_not_called()


def test_sync_symlinks_retries_request_error_until_success():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    transport.post.side_effect = [httpx.RequestError("connection refused"), _ok_response()]
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep:
        result = plugin.sync_symlinks([])

    assert result["success"] is True
    assert transport.post.call_count == 2
    sleep.assert_called_once_with(1)


def test_sync_symlinks_stops_after_bounded_transient_retries():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    unavailable = httpx.Response(
        status_code=503,
        content=b"engine starting",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=unavailable)
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep:
        result = plugin.sync_symlinks([])

    assert result["success"] is False
    assert transport.post.call_count == 4
    assert sleep.call_args_list == [call(1), call(2), call(4)]


def test_sync_symlinks_is_not_async():
    """Regression guard — 11 call sites 不 await。"""
    import inspect
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    assert not inspect.iscoroutinefunction(BaasDeviceSyncService.sync_symlinks)


# ── sync_bot_config ──────────────────────────────────────────────────────


def test_sync_bot_config_calls_transport_with_role_visibility():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport(
        response=_ok_response(json_body={"message": "ok", "data": {"x": 1}})
    )
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_bot_config(
        bot_id="bot_xyz",
        binding_id=99,
        public="1",
        permission_owner="owner",
        user_id="u_1",
        nick_name="Alice",
    )

    assert result["success"] is True
    transport.post.assert_called_once_with(
        "/api/bot/config",
        json={"role": "OWNER", "visibility": "PUBLIC"},
    )


def test_sync_bot_config_returns_failure_on_empty_binding_id():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_bot_config(
        bot_id="bot_xyz", binding_id=0, public="1",
        permission_owner="owner", user_id="u_1", nick_name="Alice",
    )

    assert result["success"] is False
    transport.post.assert_not_called()


def test_sync_bot_config_returns_failure_on_http_error():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    err_resp = httpx.Response(
        status_code=500, content=b"server error",
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=err_resp)
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_bot_config(
        bot_id="bot_xyz", binding_id=99, public="1",
        permission_owner="owner", user_id="u_1", nick_name="Alice",
    )

    assert result["success"] is False


def test_sync_bot_config_returns_failure_on_request_error():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport(
        side_effect=httpx.RequestError("connection refused")
    )
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    result = plugin.sync_bot_config(
        bot_id="bot_xyz", binding_id=99, public="1",
        permission_owner="owner", user_id="u_1", nick_name="Alice",
    )

    assert result["success"] is False


def test_sync_bot_config_visibility_private_when_public_zero():
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    plugin.sync_bot_config(
        bot_id="bot_xyz", binding_id=99, public="0",
        permission_owner="caller", user_id="u_1", nick_name="Alice",
    )

    call_kwargs = transport.post.call_args.kwargs
    assert call_kwargs["json"] == {"role": "CALLER", "visibility": "PRIVATE"}


# ── MCP delegation(收编后走注入的 transport，与 symlinks 同款平台分流） ─


def test_mcp_delegations_go_through_transport():
    """MCP 4 方法把注入的 transport 传给 mcp_device_transport.*，让平台自决。"""
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = _make_transport()
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.mcp_transport") as mt:
        mt.filter_servers.return_value = True
        mt.push_single_mcp.return_value = True
        mt.remove_mcp.return_value = True
        mt.probe_mcp.return_value = True
        assert plugin.sync_all_mcp_servers([]) is True
        assert plugin.sync_single_mcp({"server_code": "a"}) is True
        assert plugin.sync_remove_mcp("a") is True
        assert plugin.has_mcp("a") is True

    mt.push_single_mcp.assert_called_once_with(
        transport,
        {"server_code": "a"},
        api_key=None,
        custom_headers=None,
        endpoint_env="PROD",
        transport_protocol=None,
        url_override=None,
        strict_transport_protocol=False,
    )
    mt.probe_mcp.assert_called_once_with(transport, "a")
    mt.remove_mcp.assert_called_once_with(transport, "a")
    mt.filter_servers.assert_called_once_with(transport, [])


def test_sync_symlinks_returns_failure_on_generic_exception():
    """transport 抛非 httpx 通用 Exception → sync_symlinks 返 success=False(L109-111 兜底)。"""
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    transport = MagicMock()
    transport.post.side_effect = RuntimeError("unexpected boom")
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())
    result = plugin.sync_symlinks([])

    assert result["success"] is False
    assert "同步失败" in result["message"]


@pytest.mark.parametrize(
    ("status_code", "body"),
    [
        (502, '{"detail": {"error": "MACHINE_OFFLINE", "message": "offline"}}'),
        (502, '{"detail": {"error": "MACHINE_NOT_CONNECTED"}}'),
        (503, '{"detail": {"error": "DEVICE_OFFLINE"}}'),
        (503, '{"detail": {"error": "MACHINE_NOT_FOUND"}}'),
        (503, '{"detail": {"error": "INSTANCE_NOT_ASSIGNED"}}'),
        (404, '{"detail": {"error": "NO_ACTIVE_DEVICES"}}'),
    ],
)
def test_sync_symlinks_short_circuits_structured_offline_without_retries(
    status_code, body, caplog
):
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    offline_resp = httpx.Response(
        status_code=status_code,
        text=body,
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport(response=offline_resp)
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with (
        caplog.at_level(logging.WARNING),
        patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep,
    ):
        result = plugin.sync_symlinks([])

    assert result["success"] is False
    assert transport.post.call_count == 1
    sleep.assert_not_called()
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_sync_symlinks_still_retries_startup_503_no_active_devices():
    """Startup-window 503 NO_ACTIVE_DEVICES is transient, not steady-state offline."""
    from agentclaw.community.core.devices.services.baas_device_sync import BaasDeviceSyncService

    starting = httpx.Response(
        status_code=503,
        text='{"detail": {"error": "NO_ACTIVE_DEVICES"}}',
        request=httpx.Request("POST", "http://fake/"),
    )
    transport = _make_transport()
    transport.post.side_effect = [starting, _ok_response()]
    plugin = BaasDeviceSyncService(transport=transport, conn_info=_conn_info())

    with patch("agentclaw.community.core.devices.services.baas_device_sync.time.sleep") as sleep:
        result = plugin.sync_symlinks([])

    assert result["success"] is True
    assert transport.post.call_count == 2
    sleep.assert_called_once_with(1)
