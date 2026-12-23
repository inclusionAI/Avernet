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
@pytest.mark.parametrize(
    "error_factory",
    [
        # 502 死设备文案的 BotServiceError 也必须保持 ERROR: BaaS 的 502
        # DEVICE_CONNECTION_FAILED 覆盖存活沙箱的网络断连, 降级会造成监控盲区。
        lambda: BotServiceError(
            "部分设备热更新失败: verify: BaaS 设备 header 更新失败: BaaS API error: 502"
        ),
        lambda: BotServiceError("服务 Bot 没有可用的设备 binding"),
        lambda: _bot_service_error_with_http_cause(500, "INTERNAL_ERROR"),
        lambda: _bot_service_error_with_http_cause(403, "FORBIDDEN"),
        lambda: _bot_service_error_with_connect_error(),
    ],
)
async def test_http_callback_bot_service_error_stays_error_with_retryable_500(
    monkeypatch, error_factory
):
    """Every BotServiceError (including dead-device 502 text) logs ERROR, never WARNING."""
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

    # 响应契约原样(可重试 500)。
    assert response.success is False
    assert response.error_code == 500
    assert response.data is None
    test_logger.warning.assert_not_called()
    error_calls = [
        call for call in test_logger.error.call_args_list
        if call.args and "Bot service error" in str(call.args[0])
    ]
    assert len(error_calls) == 1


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



@pytest.mark.asyncio
async def test_http_callback_all_dead_verify_skip_returns_success_without_error_log(
    monkeypatch,
):
    """verify 全 confirmed-dead-502 批次被 service 层 skip 后, 回调走成功路径:
    不再产出 `Bot service error: 部分设备热更新失败` 的 ERROR 行
    (该行即线上逐轮换波次重复的巡检签名根因, 详见 test_bot_passport 聚合测试)。"""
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
    # 判定行为发生在 BotService 聚合层(见 TestPublishVerifyDeadDeviceSkip);
    # 此处锁定 router 对成功结果的契约: 200 且零 ERROR。
    svc.hot_update_passport_token_to_device.return_value = {
        "token_prefix": "tok-test",
        "bindings": [
            {"binding_id": 1399888, "type": "draft", "device_count": 1, "devices": []}
        ],
    }

    response = await refresh_bot_passport_token(request=request, bot_service=svc)

    assert response.success is True
    assert response.error_code != 500
    test_logger.error.assert_not_called()
