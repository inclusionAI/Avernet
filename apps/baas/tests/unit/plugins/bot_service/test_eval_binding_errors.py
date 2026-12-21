from unittest.mock import AsyncMock, MagicMock

import pytest

from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.plugins.bot_service import AiohttpBotServicePlugin


class TestEvalBindingErrors:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message_template",
        [
            # Exact upstream contract (bot_publish_service eval fallback path):
            # 未找到 bot_id={bot_id} 的评测环境绑定信息（task_uuid=..., 两条路径均无结果）
            "未找到 bot_id=bot_001 的评测环境绑定信息"
            "（task_uuid=t-1, 两条路径均无结果）",
            # Same template without the trailing「信息」qualifier.
            "未找到 bot_id=bot_001 的评测环境绑定",
            # Spacing variants of the same template (no / extra spaces).
            "未找到bot_id=bot_001的评测环境绑定信息",
            "未找到  bot_id=bot_001  的评测环境绑定信息（task_uuid=t-1）",
        ],
    )
    async def test_get_binding_envelope_eval_binding_missing_maps_not_found(
        self, message_template
    ):
        """success=false, 500 with missing eval-environment binding message → PaasError(NOT_FOUND).

        The backend reports a bot with no eval-environment binding as a 500
        business failure whose message follows the exact template
        ``未找到 bot_id=... 的评测环境绑定（信息）（...）`` (see
        ``_binding_errors`` for the recorded upstream contract). That is a
        binding miss, not a platform fault: it must surface as NOT_FOUND so
        binding resolution can degrade to "binding not found" instead of
        crashing message delivery with PLATFORM_ERROR.
        """
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com",
        )

        api_response = {
            "success": False,
            "message": message_template,
            "error_code": 500,
            "data": None,
        }

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value=api_response)
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.closed = False
        mock_session.close = AsyncMock()

        plugin._session = mock_session

        with pytest.raises(PaasError) as exc_info:
            await plugin.get_binding("bot_001", "owner_001", "eval")

        assert exc_info.value.code == ErrorCode.NOT_FOUND
        assert "评测环境绑定" in str(exc_info.value)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "message",
        [
            # Worst-case collisions from the review card: genuine platform
            # faults whose 500 message merely *contains* both words in an
            # order the anchored template does not match.
            "查询评测环境绑定失败：未找到可用的后端实例",
            "评测环境绑定服务异常，未找到下游路由",
            # Missing the bot_id token ⇒ not the upstream template.
            "未找到评测环境绑定记录：请先发布评测环境",
        ],
    )
    async def test_get_binding_envelope_word_collision_500_still_maps_platform_error(
        self, message
    ):
        """Anchored template prevents swallowing genuine 5xx as NOT_FOUND.

        A real platform fault whose message happens to contain both
        ``评测环境绑定`` and ``未找到`` (in any other arrangement) must keep
        the PLATFORM_ERROR classification — only the exact ordered
        ``未找到 bot_id=… 的评测环境绑定`` upstream template maps to
        NOT_FOUND.
        """
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com",
        )

        api_response = {
            "success": False,
            "message": message,
            "error_code": 500,
            "data": None,
        }

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value=api_response)
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.closed = False
        mock_session.close = AsyncMock()

        plugin._session = mock_session

        with pytest.raises(PaasError) as exc_info:
            await plugin.get_binding("bot_001", "owner_001", "eval")

        assert exc_info.value.code == ErrorCode.PLATFORM_ERROR

    @pytest.mark.asyncio
    async def test_get_binding_all_eval_miss_falls_through_to_verify(self):
        """stage="all": online stage returns the eval-binding-miss 500 envelope
        (real HTTP path) → classified NOT_FOUND → loop continues → verify hit.

        Proves the stage="all" fall-through for the specific eval-binding-miss
        classification introduced for message delivery, not just for generic
        NOT_FOUND errors.
        """
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com",
        )

        miss_response = {
            "success": False,
            "message": "未找到 bot_id=bot_001 的评测环境绑定信息"
            "（task_uuid=t-1, 两条路径均无结果）",
            "error_code": 500,
            "data": None,
        }
        verify_binding = {
            "success": True,
            "message": "ok",
            "error_code": 0,
            "data": {
                "bot_id": "bot_001",
                "owner_id": "20881234",
                "bot_type": "service",
                "engine_type": "openclaw",
                "publish_id": 2,
                "publish_status": "validating",
                "binding_id": 303,
                "device_provider": "baas",
                "device_id": "BOT-xyz",
            },
        }

        def make_response(envelope):
            response = MagicMock()
            response.status = 200
            response.json = AsyncMock(return_value=envelope)
            response.__aenter__ = AsyncMock(return_value=response)
            response.__aexit__ = AsyncMock(return_value=False)
            return response

        mock_session = MagicMock()
        mock_session.get = MagicMock(
            side_effect=[make_response(miss_response), make_response(verify_binding)]
        )
        mock_session.closed = False
        mock_session.close = AsyncMock()

        plugin._session = mock_session

        result = await plugin.get_binding("bot_001", "20881234", "all")

        assert result.binding_id == 303
        assert result.publish_status == "validating"
        assert mock_session.get.call_count == 2

    @pytest.mark.asyncio
    async def test_get_binding_envelope_other_500_still_maps_platform_error(self):
        """success=false, unrelated 500 message → still PaasError(PLATFORM_ERROR).

        Guards against the eval-binding heuristic over-matching: only the
        missing eval-environment binding wording is added to NOT_FOUND; other
        500 business failures keep the PLATFORM_ERROR classification.
        """
        plugin = AiohttpBotServicePlugin(
            base_url="https://agentclaw.example.com",
        )

        api_response = {
            "success": False,
            "message": "internal upstream failure while querying binding",
            "error_code": 500,
            "data": None,
        }

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value=api_response)
        mock_response.__aenter__ = AsyncMock(return_value=mock_response)
        mock_response.__aexit__ = AsyncMock(return_value=False)

        mock_session = MagicMock()
        mock_session.get = MagicMock(return_value=mock_response)
        mock_session.closed = False
        mock_session.close = AsyncMock()

        plugin._session = mock_session

        with pytest.raises(PaasError) as exc_info:
            await plugin.get_binding("bot_001", "owner_001", "online")

        assert exc_info.value.code == ErrorCode.PLATFORM_ERROR
