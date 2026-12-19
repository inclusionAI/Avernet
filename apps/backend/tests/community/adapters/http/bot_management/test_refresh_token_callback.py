"""refresh-token 回调按 (bot_id, owner_workno) 跨租户解析,不被 tenant guard 挡。"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.requests import ClientDisconnect

from agentclaw.community.core.bot_management.services.bot_service import (
    BotNotFoundError,
    BotService,
    BotServiceError,
)
from agentclaw.community.adapters.http.bot_management.router import (
    refresh_bot_passport_token,
)


def _svc_with_bot(bot: dict | None) -> BotService:
    svc = BotService.__new__(BotService)
    svc._scheduled_caller_refresh = None
    svc._bot_app_grant_provider = lambda: MagicMock()
    svc._repository = MagicMock()
    svc._repository.get_by_id_and_owner.return_value = bot
    svc._passport_plugin = MagicMock()
    return svc


def test_callback_passes_cross_tenant_option():
    # 关键契约:hot_update_passport_token_to_device 的 bot 查询带 skip_avernet_tenant_guard
    # (回调走 /api→默认租户,外部租户 bot 需跨租户直查)。下游链路可能需更多 mock,
    # 这里只断言 lookup 调用契约,允许下游抛错。
    bot = {"bot_id": "20260731_abcd1234", "owner_id": "user001", "bot_type": "personal",
           "binding_id": None, "ext": {}}
    svc = _svc_with_bot(bot)
    try:
        svc.hot_update_passport_token_to_device(
            bot_id="20260731_abcd1234", user_id="user001", token="tok_xyz"
        )
    except Exception:
        pass  # 下游 device 热更新链路可能需更多 mock;本测试只锁定 lookup 契约
    call = svc._repository.get_by_id_and_owner.call_args
    assert call.kwargs["execution_options"]["skip_avernet_tenant_guard"] is True


def test_callback_missing_bot_raises_not_found():
    svc = _svc_with_bot(None)
    with pytest.raises(BotNotFoundError):
        svc.hot_update_passport_token_to_device(
            bot_id="missing", user_id="user001", token="tok"
        )


@pytest.mark.asyncio
async def test_http_callback_success_contract_is_unchanged():
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "bot_id": "service-bot-1",
            "owner_workno": "owner-1",
            "token": "tok-test",
        }
    )
    svc = MagicMock()
    svc.hot_update_passport_token_to_device.return_value = {
        "token_prefix": "fake-owner-passport-",
        "bindings": [{"binding_id": 30, "type": "caller"}],
    }

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    assert response.success is True
    assert response.error_code == 200
    assert response.message == "Passport Token 刷新成功"


@pytest.mark.asyncio
async def test_http_callback_partial_failure_keeps_retryable_500_contract():
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "bot_id": "service-bot-1",
            "owner_workno": "owner-1",
            "token": "tok-test",
        }
    )
    svc = MagicMock()
    svc.hot_update_passport_token_to_device.side_effect = BotServiceError(
        "部分设备热更新失败: caller(binding_id=30): unavailable"
    )

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    assert response.success is False
    assert response.error_code == 500
    assert response.data is None


@pytest.mark.asyncio
async def test_http_callback_client_disconnect_is_classified_not_unexpected():
    """调用方断连(starlette ClientDisconnect, str 为空)按“调用方放弃”分类。

    不再落入通用 except 产生空消息 Unexpected ERROR 噪音(线上 CDO 症状)。
    """
    request = MagicMock()
    request.json = AsyncMock(side_effect=ClientDisconnect())

    response = await refresh_bot_passport_token(request=request, bot_service=MagicMock())

    assert response.success is False
    assert response.error_code == 400
    assert response.data is None
    assert "断开" in response.message


@pytest.mark.asyncio
async def test_http_callback_unexpected_error_keeps_exception_type_in_message():
    """真实意外异常的响应消息保留异常类型,避免 CDO 只看到空消息。"""
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "bot_id": "service-bot-1",
            "owner_workno": "owner-1",
            "token": "tok-test",
        }
    )
    svc = MagicMock()
    svc.hot_update_passport_token_to_device.side_effect = RuntimeError("boom")

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    assert response.success is False
    assert response.error_code == 500
    assert "RuntimeError" in response.message


@pytest.mark.asyncio
async def test_http_callback_dead_device_bot_service_error_is_classified_warning(monkeypatch):
    """Confirmed dead-device-only BotServiceError logs WARNING while keeping retryable 500."""
    from agentclaw.community.adapters.http.bot_management import router as router_module

    test_logger = MagicMock()
    monkeypatch.setattr(router_module, "logger", test_logger)
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "bot_id": "service-bot-1",
            "owner_workno": "owner-1",
            "token": "tok-test",
        }
    )
    dead_err = BotServiceError(
        "部分设备热更新失败: verify: BaaS 设备 header 更新失败: BaaS API error: 502"
    )
    dead_err.all_dead_device_connection_failures = True
    svc = MagicMock()
    svc.hot_update_passport_token_to_device.side_effect = dead_err

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    # 响应契约原样(可重试 500)。
    assert response.success is False
    assert response.error_code == 500
    assert response.data is None
    assert "部分设备热更新失败" in response.message

    test_logger.error.assert_not_called()
    classified = [
        call for call in test_logger.warning.call_args_list
        if call.args and "Bot service error" in str(call.args[0])
    ]
    assert len(classified) == 1
    assert "部分设备热更新失败" in " ".join(str(a) for a in classified[0].args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_factory",
    [
        lambda: BotServiceError("服务 Bot 没有可用的设备 binding"),
        lambda: _bot_service_error_with_flag(
            "部分设备热更新失败: verify: BaaS API error: 500", False
        ),
        lambda: _bot_service_error_with_http_cause(500, "INTERNAL_ERROR"),
        lambda: _bot_service_error_with_http_cause(403, "FORBIDDEN"),
        lambda: _bot_service_error_with_connect_error(),
    ],
)
async def test_http_callback_non_dead_bot_service_error_stays_error(monkeypatch, error_factory):
    """Non-dead-device BotServiceError (500/403/ConnectError/missing binding/mixed) stays ERROR."""
    from agentclaw.community.adapters.http.bot_management import router as router_module

    test_logger = MagicMock()
    monkeypatch.setattr(router_module, "logger", test_logger)
    request = MagicMock()
    request.json = AsyncMock(
        return_value={
            "bot_id": "service-bot-1",
            "owner_workno": "owner-1",
            "token": "tok-test",
        }
    )
    svc = MagicMock()
    svc.hot_update_passport_token_to_device.side_effect = error_factory()

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    assert response.success is False
    assert response.error_code == 500
    assert response.data is None
    test_logger.warning.assert_not_called()
    error_calls = [
        call for call in test_logger.error.call_args_list
        if call.args and "Bot service error" in str(call.args[0])
    ]
    assert len(error_calls) == 1


def _bot_service_error_with_flag(message: str, all_dead: bool) -> BotServiceError:
    err = BotServiceError(message)
    err.all_dead_device_connection_failures = all_dead
    return err


def _bot_service_error_with_http_cause(status_code: int, error_code: str) -> BotServiceError:
    import httpx

    request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = {"detail": {"error_code": error_code}}
    http_err = httpx.HTTPStatusError(f"{status_code} error", request=request, response=response)
    err = BotServiceError(f"设备热更新失败: {status_code}")
    err.__cause__ = http_err
    return err


def _bot_service_error_with_connect_error() -> BotServiceError:
    import httpx

    err = BotServiceError("设备热更新失败: ConnectError")
    err.__cause__ = httpx.ConnectError("connection refused")
    return err


def test_service_bot_hot_update_propagates_dead_device_verdict(monkeypatch):
    """Service-bot fan-out marks BotServiceError dead-device-only iff every binding failed with 502."""
    import httpx
    from agentclaw.community.core.devices.errors import is_dead_device_connection_failure

    def _dead_502() -> Exception:
        request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
        response = MagicMock()
        response.status_code = 502
        response.json.return_value = {"detail": {"error_code": "DEVICE_CONNECTION_FAILED"}}
        http_err = httpx.HTTPStatusError("502 error", request=request, response=response)
        wrapped = RuntimeError("dead device")
        wrapped.__cause__ = http_err
        return wrapped

    def _http_500() -> Exception:
        request = httpx.Request("PUT", "http://baas.test/api/v1/paas/devices/x/outbound-rule")
        response = MagicMock()
        response.status_code = 500
        response.json.return_value = {"detail": {"error_code": "INTERNAL_ERROR"}}
        http_err = httpx.HTTPStatusError("500 error", request=request, response=response)
        wrapped = RuntimeError("server error")
        wrapped.__cause__ = http_err
        return wrapped

    def _make_service_bot_svc(draft_exc: Exception, publish_exc: Exception | None = None) -> BotService:
        svc = BotService.__new__(BotService)
        svc._bot_publish_repo = MagicMock()
        if publish_exc is not None:
            record = MagicMock()
            record.id = 1
            record.ext = {"binding": {"online": 202}}
            svc._bot_publish_repo.get_by_publish_bot_id.side_effect = [record, None]
        else:
            svc._bot_publish_repo.get_by_publish_bot_id.return_value = None
        svc._device_binding_repo = MagicMock()
        svc._device_binding_repo.list_active_caller_instance_bindings.return_value = []
        svc._hot_update_by_device_binding = MagicMock(side_effect=draft_exc)
        if publish_exc is not None:
            svc._hot_update_by_publish_binding = MagicMock(side_effect=publish_exc)
        return svc

    bot = {"bot_id": "svc-1", "owner_id": "owner-1", "bot_type": "service", "binding_id": 101}

    # Pure dead-device 502 -> BotServiceError marked dead-device-only.
    svc_pure = _make_service_bot_svc(_dead_502())
    with pytest.raises(BotServiceError) as pure_exc:
        svc_pure._hot_update_service_bot_passport_token(
            bot_id="svc-1", user_id="owner-1", token="tok", bot=bot
        )
    assert is_dead_device_connection_failure(pure_exc.value) is True

    # Mixed (draft dead-device 502 + online HTTP 500) -> NOT dead-device-only.
    svc_mixed = _make_service_bot_svc(_dead_502(), publish_exc=_http_500())
    with pytest.raises(BotServiceError) as mixed_exc:
        svc_mixed._hot_update_service_bot_passport_token(
            bot_id="svc-1", user_id="owner-1", token="tok", bot=bot
        )
    assert is_dead_device_connection_failure(mixed_exc.value) is False
