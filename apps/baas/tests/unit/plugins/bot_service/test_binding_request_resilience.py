"""Unit tests for binding-request transient-error handling in AiohttpBotServicePlugin.

对抗线上观测（deliver_message binding 请求失败：PLATFORM_UNAVAILABLE /
Error in aiohttp request）逐点回归：

- 传输类瞬时错误按指数退避重试，成功后不外泄失败
- 任务取消（CancelledError）必须立即上抛，不被吞成重试或 PLATFORM_UNAVAILABLE
- 重试耗尽后 PaasError 保留底层异常类型与 bot_id/stage/attempts 维度，
  保证 CDO 告警可归因
- 退避时长按 _binding_retry_delay 指数增长并封顶
- 并发 _get_session 只创建一个 ClientSession（防泄漏竞态）
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest

from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.plugins.bot_service import AiohttpBotServicePlugin
from secbaas.community.plugins.bot_service.real._plugin import (
    _BINDING_MAX_ATTEMPTS,
    _binding_retry_delay,
)
from secbaas.community.spi.bot_service import BotBindingData

# 与线上信封一致的合法 binding 响应体
_BINDING_OK_RESPONSE = {
    "success": True,
    "message": "查询成功",
    "error_code": None,
    "data": {
        "bot_id": "bot_service_001",
        "owner_id": "20881234",
        "bot_type": "service",
        "engine_type": "openclaw",
        "publish_id": 9527,
        "publish_status": "success",
        "binding_id": 202,
        "device_provider": "baas",
        "device_id": "BOT-82e5aab5637941b689e733bd35dd982f",
    },
}


def _ok_responseMock():
    mock_response = MagicMock()
    mock_response.status = 200
    mock_response.json = AsyncMock(return_value=_BINDING_OK_RESPONSE)
    mock_response.__aenter__ = AsyncMock(return_value=mock_response)
    mock_response.__aexit__ = AsyncMock(return_value=False)
    return mock_response


def _ok_session_mock(response=None):
    """一个正常工作的 aiohttp session mock。"""
    mock_session = MagicMock()
    mock_session.get = MagicMock(return_value=response or _ok_responseMock())
    mock_session.closed = False
    mock_session.close = AsyncMock()
    return mock_session


# ==================== Tests: retry helper ============================


class TestBindingRetryDelay:
    def test_delay_grows_exponentially(self):
        """base=0.5s，attempt 1/2/3 的退避分别为 0.5/1.0/2.0。"""
        assert _binding_retry_delay(1) == pytest.approx(0.5)
        assert _binding_retry_delay(2) == pytest.approx(1.0)

    def test_delay_capped(self):
        """退避封顶 2.0s：更大的 attempt 不再增长。"""
        assert _binding_retry_delay(3) == pytest.approx(2.0)
        assert _binding_retry_delay(4) == pytest.approx(2.0)
        assert _binding_retry_delay(100) == pytest.approx(2.0)


# ==================== Tests: transient retry & final error ===========


class TestGetBindingTransientRetry:
    async def test_transient_error_retried_then_succeeds(self):
        """前两次传输错误、第三次成功：重试生效且返回合法 BotBindingData。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        session.get = MagicMock(
            side_effect=[
                aiohttp.ClientConnectionError("Error in aiohttp request"),
                aiohttp.ClientConnectionError("Error in aiohttp request"),
                _ok_responseMock(),
            ]
        )
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            result = await plugin.get_binding("bot_service_001", "20881234", "online")

        assert isinstance(result, BotBindingData)
        assert result.binding_id == 202
        assert session.get.call_count == 3
        assert mock_sleep.await_count == 2
        # 重试间隔必须按指数退避（0.5 -> 1.0）
        awaited_delays = [c.args[0] for c in mock_sleep.await_args_list]
        assert awaited_delays == pytest.approx([0.5, 1.0])
        await plugin.close()

    async def test_retry_backoff_delays_progressive(self):
        """patch asyncio.sleep 验证退避序列与 _binding_retry_delay 一致：
        每次重试前 sleep 一次，间隔按指数增长直至重试耗尽。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        session.get = MagicMock(
            side_effect=[aiohttp.ClientError("boom")] * _BINDING_MAX_ATTEMPTS
        )
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            with pytest.raises(PaasError):
                await plugin.get_binding("bot_service_001", "20881234", "online")

        awaited_delays = [c.args[0] for c in mock_sleep.await_args_list]
        assert awaited_delays == pytest.approx(
            [_binding_retry_delay(n) for n in range(1, _BINDING_MAX_ATTEMPTS)]
        )
        await plugin.close()

    async def test_cancelled_error_propagates_immediately(self):
        """CancelledError 不被当成瞬时错误：立即上抛，不重试、不转 PaasError。

        线上缺陷面：旧 ``except BaseException`` 会吞掉任务取消并继续
        sleep/重试，将取消拖成 PLATFORM_UNAVAILABLE。
        """
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        session.get = MagicMock(side_effect=asyncio.CancelledError())
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            with pytest.raises(asyncio.CancelledError):
                await plugin.get_binding("bot_service_001", "20881234", "online")

        assert session.get.call_count == 1
        mock_sleep.assert_not_awaited()
        await plugin.close()

    async def test_platform_unavailable_keeps_type_and_context(self):
        """重试耗尽：PaasError=PLATFORM_UNAVAILABLE 且消息含异常类型名、
        bot_id、stage 与 attempts，供线上告警归因。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        inner = aiohttp.ClientConnectionError("Error in aiohttp request")
        session.get = MagicMock(side_effect=_BINDING_MAX_ATTEMPTS * [inner])
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()):
            with pytest.raises(PaasError) as exc_info:
                await plugin.get_binding("bot_service_001", "20881234", "online")

        err = exc_info.value
        assert err.code == ErrorCode.PLATFORM_UNAVAILABLE
        assert type(exc_info.value.__cause__).__name__ == "ClientConnectionError"
        assert "binding request failed" in str(err)
        assert "ClientConnectionError" in str(err)
        assert "Error in aiohttp request" in str(err)
        assert "bot_service_001" in str(err)
        assert "stage=online" in str(err)
        assert f"attempts={_BINDING_MAX_ATTEMPTS}" in str(err)
        await plugin.close()

    async def test_http_status_error_not_retried(self):
        """HTTP 4xx/5xx 映射为 PaasError 的路径保持原语义：不重试直接抛。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        error_response = MagicMock()
        error_response.status = 500
        error_response.json = AsyncMock(
            return_value={"message": "Internal Server Error"}
        )
        error_response.__aenter__ = AsyncMock(return_value=error_response)
        error_response.__aexit__ = AsyncMock(return_value=False)
        session.get = MagicMock(return_value=error_response)
        plugin._session = session

        with pytest.raises(PaasError):
            await plugin.get_binding("bot_service_001", "20881234", "online")
        assert session.get.call_count == 1
        await plugin.close()

    async def test_malformed_json_body_retried_then_wrapped(self):
        """200 + 非法 JSON body（JSONDecodeError/ValueError）按瞬时错误处理：
        重试耗尽后包装为 PLATFORM_UNAVAILABLE，不得裸穿出 ValueError。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        bad_response = MagicMock()
        bad_response.status = 200
        bad_response.json = AsyncMock(side_effect=ValueError("Expecting value"))
        bad_response.__aenter__ = AsyncMock(return_value=bad_response)
        bad_response.__aexit__ = AsyncMock(return_value=False)
        session.get = MagicMock(return_value=bad_response)
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()):
            with pytest.raises(PaasError) as exc_info:
                await plugin.get_binding("bot_service_001", "20881234", "online")

        err = exc_info.value
        assert err.code == ErrorCode.PLATFORM_UNAVAILABLE
        assert "ValueError" in str(err)
        assert "Expecting value" in str(err)
        assert session.get.call_count == _BINDING_MAX_ATTEMPTS
        await plugin.close()

    async def test_unexpected_internal_error_wrapped_without_retry(self):
        """非传输、非取消的意外异常不重试，直接包装为 PaasError，
        保持调用方只按 PaasError 契约处理的可观测语义。"""
        plugin = AiohttpBotServicePlugin(base_url="https://agentclaw.example.com")
        session = _ok_session_mock()
        session.get = MagicMock(side_effect=KeyError("unexpected"))
        plugin._session = session

        with patch("asyncio.sleep", new=AsyncMock()) as mock_sleep:
            with pytest.raises(PaasError) as exc_info:
                await plugin.get_binding("bot_service_001", "20881234", "online")

        err = exc_info.value
        assert err.code == ErrorCode.PLATFORM_UNAVAILABLE
        assert "KeyError" in str(err)
        assert "bot_service_001" in str(err)
        assert "stage=online" in str(err)
        assert session.get.call_count == 1
        mock_sleep.assert_not_awaited()
        await plugin.close()


# ==================== Tests: session lifecycle ========================


class TestGetSessionConcurrency:
    async def test_concurrent_get_session_creates_single_session(self):
        """并发 _get_session 只 new 一个 ClientSession，杜绝泄漏竞态。"""
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com", timeout=5.0
        )
        created = []

        def fake_client_session_factory(*args, **kwargs):
            fake = MagicMock()
            fake.closed = False
            fake.close = AsyncMock()
            created.append(fake)
            return fake

        with patch.object(
            aiohttp, "ClientSession", side_effect=fake_client_session_factory
        ):
            sessions = await asyncio.gather(
                plugin._get_session(), plugin._get_session(), plugin._get_session()
            )

        assert len(created) == 1
        assert sessions[0] is created[0]
        assert plugin._session is created[0]
        await plugin.close()

    async def test_session_recreated_after_close(self):
        """close() 后再次取用会重建 session，同样是单实例。"""
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com", timeout=5.0
        )
        created = []

        def fake_client_session_factory(*args, **kwargs):
            fake = MagicMock()
            fake.closed = False
            fake.close = AsyncMock()
            created.append(fake)
            return fake

        with patch.object(
            aiohttp, "ClientSession", side_effect=fake_client_session_factory
        ):
            first = await plugin._get_session()
            await plugin.close()
            # 模拟外部环境把 session 置为 None 后的重建路径
            second = await plugin._get_session()

        assert len(created) == 2
        assert first is created[0]
        assert second is created[1]
        await plugin.close()
