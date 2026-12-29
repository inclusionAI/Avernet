"""Message result and abort endpoint tests."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException, status

from secbaas.community.adapters.web.routers.open_api.message_router import (
    abort_message,
    get_message_result,
)
from secbaas.community.api.bot_runtime import (
    BotRunAbortResult,
    BotRunAlreadyTerminatedError,
)
from secbaas.community.api.open_api import OpenAPICode

from .test_message_router import _make_api_key_record, _make_run_record

# ── get_message_result ──────────────────────────────────────


class TestGetMessageResult:
    """Tests for get_message_result endpoint (lines 183-239)."""

    # ── helpers ──

    @staticmethod
    def _make_runner(record_or_side_effect):
        """Create a mock BotRunner."""
        mock_runner = MagicMock()
        if callable(record_or_side_effect):
            mock_runner.get_result = MagicMock(side_effect=record_or_side_effect)
        else:
            mock_runner.get_result = MagicMock(return_value=record_or_side_effect)
        return mock_runner

    # ── auth: app_type check ──

    @pytest.mark.asyncio
    async def test_non_system_app_type_returns_403(self):
        """app_type not in ('system','app') → 403."""
        api_key = _make_api_key_record(app_type="user")
        mock_runner = MagicMock()

        with pytest.raises(HTTPException) as exc:
            await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=mock_runner,
            )
        assert exc.value.status_code == 403
        assert exc.value.detail["code"] == OpenAPICode.FORBIDDEN

    # ── api_key_prefix mismatch (横向越权) ──

    @pytest.mark.asyncio
    async def test_different_api_key_prefix_returns_business_error(self):
        """api_key_prefix mismatch → BUSINESS_ERROR with data=None."""
        api_key = _make_api_key_record()
        record = _make_run_record(api_key_prefix="kp-OTHER")

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.code == OpenAPICode.BUSINESS_ERROR
        assert result.message == "Message not found: msg-001"
        assert result.data is None

    # ── happy path: full result with content + extra ──

    @pytest.mark.asyncio
    async def test_full_result_with_content_and_extra(self):
        """Complete result: content + extra, session from metadata."""
        api_key = _make_api_key_record()
        record = _make_run_record()

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.code == 0
        assert result.message == "success"
        data = result.data
        assert data.message_id == record.run_id
        assert data.bot_id == record.bot_id
        assert data.session_id == "sess-1"  # from metadata
        assert data.status == record.status
        assert data.result is not None
        assert data.result.content == "reply"
        assert data.result.extra is not None
        assert data.result.extra.usage == {"prompt_tokens": 10, "completion_tokens": 5}

    # ── result_content but no result_extra ──

    @pytest.mark.asyncio
    async def test_result_content_without_extra(self):
        """result_content present, no result_extra → extra=None."""
        api_key = _make_api_key_record()
        record = _make_run_record(result_extra=None)

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.result is not None
        assert result.data.result.content == "reply"
        assert result.data.result.extra is None

    # ── no result_content → result_data=None ──

    @pytest.mark.asyncio
    async def test_no_result_content(self):
        """No result_content → result is None."""
        api_key = _make_api_key_record()
        record = _make_run_record(result_content=None, result_extra=None)

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.result is None

    # ── session_id from result_extra when metadata absent ──

    @pytest.mark.asyncio
    async def test_session_id_from_result_extra(self):
        """Session from result_extra when metadata has no session_id."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata={"other": "val"},
            result_extra={"session_id": "sess-from-extra", "usage": None},
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.session_id == "sess-from-extra"

    # ── session_id from result_extra when metadata is None ──

    @pytest.mark.asyncio
    async def test_session_id_from_result_extra_when_metadata_none(self):
        """Session from result_extra when metadata is None."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata=None,
            result_extra={"session_id": "sess-from-extra", "usage": None},
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.session_id == "sess-from-extra"

    @pytest.mark.asyncio
    async def test_session_id_from_result_extra_when_metadata_session_id_none(self):
        """A null metadata session ID falls back to a valid result_extra value."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata={"session_id": None},
            result_extra={"session_id": "sess-from-extra", "usage": None},
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.session_id == "sess-from-extra"

    # ── session_id empty (neither metadata nor result_extra) ──

    @pytest.mark.asyncio
    async def test_empty_session_id(self):
        """Empty session_id when no metadata and result_extra lacks session_id."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata=None,
            result_content=None,
            result_extra=None,
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.session_id == ""

    # ── error field propagated ──

    @pytest.mark.asyncio
    async def test_error_field_propagated(self):
        """Record with error field → response includes error."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            result_content=None,
            result_extra=None,
            status="FAILED",
            error="Something went wrong",
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.data.error == "Something went wrong"

    # ── KeyError from get_by_run_id → 404 ──

    @pytest.mark.asyncio
    async def test_keyerror_raises_404(self):
        """KeyError inside get_by_run_id → 404."""
        api_key = _make_api_key_record()
        mock_runner = MagicMock()
        mock_runner.get_result = MagicMock(side_effect=KeyError("_db_lookup"))

        with pytest.raises(HTTPException) as exc:
            await get_message_result(
                message_id="no-such-msg",
                api_key_record=api_key,
                bot_runner=mock_runner,
            )
        assert exc.value.status_code == 404
        assert exc.value.detail["code"] == 40401
        assert "no-such-msg" in exc.value.detail["message"]

    # ── app_type=app passes auth ──

    @pytest.mark.asyncio
    async def test_app_app_type_passes_auth(self):
        """app_type='app' should pass the auth check."""
        api_key = _make_api_key_record(app_type="app")
        record = _make_run_record()

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
        assert result.code == 0

    # ── validate_policy called with correct args ──

    @pytest.mark.asyncio
    async def test_validate_policy_called(self):
        """validate_policy called with api_key_record and bot_id from record."""
        api_key = _make_api_key_record()
        record = _make_run_record(bot_id="bot-42:entity-7")

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-42:entity-7",
        ) as mock_policy:
            await get_message_result(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
            )
            mock_policy.assert_called_once_with(api_key, "bot-42:entity-7")


# ── abort_message ────────────────────────────────────────────


class TestAbortMessage:
    """Tests for the abort_message endpoint."""

    @staticmethod
    def _make_runner(record_or_side_effect):
        """Create a mock BotRunner."""
        mock_runner = MagicMock()
        if isinstance(record_or_side_effect, BaseException):
            mock_runner.get_result = MagicMock(side_effect=record_or_side_effect)
        else:
            mock_runner.get_result = MagicMock(return_value=record_or_side_effect)
        return mock_runner

    @staticmethod
    def _make_abort_service(result=None, error=None):
        service = MagicMock(spec=["abort_runs_by_session", "abort_run_by_id"])
        service.abort_runs_by_session = AsyncMock(
            return_value=result, side_effect=None if error is None else error
        )
        service.abort_run_by_id = AsyncMock(
            return_value=BotRunAbortResult(aborted=False, aborted_run_ids=[])
        )
        return service

    @pytest.mark.asyncio
    async def test_success_with_session_id_in_metadata(self):
        """happy path delegates bot/session cancellation to Bcn service."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata={"session_id": "sess-1", "bcn_group_id": "group-1"}
        )
        runner = self._make_runner(record)
        abort_service = self._make_abort_service(
            BotRunAbortResult(aborted=True, aborted_run_ids=["msg-001"])
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=runner,
                bot_run_abort_service=abort_service,
            )

        assert result.code == 0
        assert result.data.aborted is True
        assert result.data.aborted_run_ids == ["msg-001"]
        abort_service.abort_runs_by_session.assert_awaited_once_with(
            "sess-1", "bot-1:entity-1"
        )

    @pytest.mark.asyncio
    async def test_success_with_session_id_in_result_extra(self):
        """Falls back to result_extra when metadata lacks a session."""
        api_key = _make_api_key_record()
        record = _make_run_record(
            metadata=None, result_extra={"session_id": "sess-extra"}
        )
        abort_service = self._make_abort_service(
            BotRunAbortResult(aborted=False, aborted_run_ids=[])
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
                bot_run_abort_service=abort_service,
            )

        assert result.code == 0
        assert result.data.aborted is False
        assert result.data.aborted_run_ids == []
        abort_service.abort_runs_by_session.assert_awaited_once_with(
            "sess-extra", "bot-1:entity-1"
        )

    @pytest.mark.asyncio
    async def test_non_queue_run_aborted_by_run_id(self):
        """Session miss (no queue work item) falls back to cancelling the run itself."""
        api_key = _make_api_key_record()
        record = _make_run_record(metadata={"session_id": "sess-1"})
        abort_service = self._make_abort_service(
            BotRunAbortResult(aborted=False, aborted_run_ids=[])
        )
        abort_service.abort_run_by_id = AsyncMock(
            return_value=BotRunAbortResult(aborted=True, aborted_run_ids=["msg-001"])
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
                bot_run_abort_service=abort_service,
            )

        assert result.code == 0
        assert result.data.aborted is True
        assert result.data.aborted_run_ids == ["msg-001"]
        abort_service.abort_run_by_id.assert_awaited_once_with("msg-001")

    @pytest.mark.asyncio
    async def test_queue_run_aborted_by_session_skips_run_id(self):
        """Session hit already cancelled the run; the run-id abort is not repeated."""
        api_key = _make_api_key_record()
        record = _make_run_record(metadata={"session_id": "sess-1"})
        abort_service = self._make_abort_service(
            BotRunAbortResult(aborted=True, aborted_run_ids=["msg-001"])
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
                bot_run_abort_service=abort_service,
            )

        assert result.data.aborted is True
        assert result.data.aborted_run_ids == ["msg-001"]
        abort_service.abort_run_by_id.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_terminal_non_queue_run_returns_410(self):
        """Session miss plus a terminal run raises 410 via the run-id abort."""
        api_key = _make_api_key_record()
        record = _make_run_record(metadata={"session_id": "sess-1"})
        abort_service = self._make_abort_service(
            BotRunAbortResult(aborted=False, aborted_run_ids=[])
        )
        abort_service.abort_run_by_id = AsyncMock(
            side_effect=BotRunAlreadyTerminatedError()
        )

        with (
            patch(
                "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
                return_value="bot-1:entity-1",
            ),
            pytest.raises(HTTPException) as exc,
        ):
            await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
                bot_run_abort_service=abort_service,
            )

        assert exc.value.status_code == status.HTTP_410_GONE
        assert exc.value.detail["code"] == "run_terminated"

    @pytest.mark.asyncio
    async def test_non_system_app_type_returns_403(self):
        """api_key_record.app_type outside system/app is forbidden."""
        api_key = _make_api_key_record(app_type="user")
        abort_service = self._make_abort_service()

        with pytest.raises(HTTPException) as exc:
            await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=MagicMock(),
                bot_run_abort_service=abort_service,
            )

        assert exc.value.status_code == status.HTTP_403_FORBIDDEN
        assert exc.value.detail["code"] == OpenAPICode.FORBIDDEN
        abort_service.abort_runs_by_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_api_key_prefix_mismatch_returns_business_error(self):
        """api_key_prefix mismatch returns business error and does not abort."""
        api_key = _make_api_key_record()
        record = _make_run_record(api_key_prefix="kp-OTHER")
        abort_service = self._make_abort_service()

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            result = await abort_message(
                message_id="msg-001",
                api_key_record=api_key,
                bot_runner=self._make_runner(record),
                bot_run_abort_service=abort_service,
            )

        assert result.code == OpenAPICode.BUSINESS_ERROR
        assert result.data is None
        abort_service.abort_runs_by_session.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_key_error_returns_404(self):
        """Unknown message ids produce HTTP 404."""
        api_key = _make_api_key_record()

        with pytest.raises(HTTPException) as exc:
            await abort_message(
                message_id="msg-404",
                api_key_record=api_key,
                bot_runner=self._make_runner(KeyError("msg-404")),
                bot_run_abort_service=self._make_abort_service(),
            )

        assert exc.value.status_code == status.HTTP_404_NOT_FOUND
        assert exc.value.detail["code"] == 40401

    @pytest.mark.asyncio
    async def test_terminal_run_returns_410(self):
        """Already-terminal runs reuse chat.abort's stable terminal semantics."""
        api_key = _make_api_key_record()
        record = _make_run_record(metadata={"session_id": "sess-1"})
        abort_service = self._make_abort_service(
            error=BotRunAlreadyTerminatedError("sess-1")
        )

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            with pytest.raises(HTTPException) as exc:
                await abort_message(
                    message_id="msg-001",
                    api_key_record=api_key,
                    bot_runner=self._make_runner(record),
                    bot_run_abort_service=abort_service,
                )

        assert exc.value.status_code == status.HTTP_410_GONE
        assert exc.value.detail["code"] == "run_terminated"

    @pytest.mark.asyncio
    async def test_generic_exception_returns_500(self):
        """Unexpected errors map to HTTP 500."""
        api_key = _make_api_key_record()
        abort_service = self._make_abort_service(error=RuntimeError("boom"))

        with patch(
            "secbaas.community.adapters.web.routers.open_api.message_router.validate_policy",
            return_value="bot-1:entity-1",
        ):
            with pytest.raises(HTTPException) as exc:
                await abort_message(
                    message_id="msg-001",
                    api_key_record=api_key,
                    bot_runner=self._make_runner(_make_run_record()),
                    bot_run_abort_service=abort_service,
                )

        assert exc.value.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        assert exc.value.detail["code"] == 50001
