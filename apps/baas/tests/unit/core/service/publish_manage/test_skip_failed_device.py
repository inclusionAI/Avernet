"""Tests for skipping failed devices and resuming the publish.

The behaviour that matters most is not "the record changed" but "the publish
actually continues": a stage failure rewrites every PENDING record of every
batch, so skipping one device is only useful if those records are rolled back
and the failed batches are re-opened.
"""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from secbaas.community.api.publish_manage import PublishRecordResult
from secbaas.community.core.repository.publish_record import (
    PublishRecordExtraConfig,
)
from secbaas.community.core.service.publish_manage import DefaultPublishService
from secbaas.community.core.service.publish_manage._publish_retry_orchestrator import (
    STAGE_CLEANUP_MESSAGE,
)


def _svc() -> DefaultPublishService:
    svc = DefaultPublishService(
        bot_repo=MagicMock(),
        device_repo=MagicMock(),
        rel_repo=MagicMock(),
        session_repo=MagicMock(),
        publish_repo=MagicMock(),
        batch_repo=MagicMock(),
        publish_record_repo=MagicMock(),
        template_service=MagicMock(),
        bot_service=MagicMock(),
        device_service=MagicMock(),
    )
    svc._publish_record_repo.database_now.return_value = datetime.now()
    svc._device_repo.get_by_device_uuid.return_value = MagicMock(id=11)
    return svc


def _publish(status: str = "FAILED") -> MagicMock:
    pub = MagicMock()
    pub.id = 9
    pub.status = status
    pub.extra_config = {}
    return pub


def _record(
    *,
    id: int = 1,
    status: str = "FAILED",
    device_uuid: str | None = None,
    result_message: str = "Device start failed",
    extra: dict | None = None,
) -> MagicMock:
    rec = MagicMock()
    rec.id = id
    rec.device_uuid = device_uuid if device_uuid is not None else f"dev-{id}"
    rec.result_status = status
    rec.result_message = result_message
    rec.extra_config = extra or {}
    return rec


def _cleanup_record(id: int = 5) -> MagicMock:
    return _record(
        id=id,
        result_message=STAGE_CLEANUP_MESSAGE,
        extra={"cleanup_reason": "stage_failed"},
    )


@pytest.fixture
def env():
    with patch(
        "secbaas.community.core.service.publish_manage._publish_service.get_current_env",
        return_value="test",
    ):
        yield


class TestBatchVerdict:
    def test_skipped_does_not_block(self, env):
        """A SKIPPED record lets the batch complete."""
        svc = _svc()
        svc._publish_record_repo.count_records_by_batch_id.return_value = {
            "SUCCESS": 3,
            "SKIPPED": 1,
        }
        with patch(
            "secbaas.community.core.service.publish_manage._publish_service.get_current_env",
            return_value="test",
        ):
            import asyncio

            svc._publish_batch_repo.get_by_id.return_value = MagicMock(
                id=5, stage="PREPUB"
            )
            svc._check_stage_advancement = AsyncMock()
            asyncio.run(
                svc._check_batch_completion(tenant="t", batch_id=5, publish_id=9)
            )

        assert svc._publish_batch_repo.update_status.call_args.kwargs["status"] == (
            "COMPLETED"
        )

    def test_real_failure_still_blocks(self, env):
        svc = _svc()
        svc._publish_record_repo.count_records_by_batch_id.return_value = {
            "SUCCESS": 2,
            "FAILED": 1,
            "SKIPPED": 1,
        }
        import asyncio

        svc._publish_batch_repo.get_by_id.return_value = MagicMock(id=5, stage="PREPUB")
        svc._check_stage_advancement = AsyncMock()
        asyncio.run(svc._check_batch_completion(tenant="t", batch_id=5, publish_id=9))

        assert svc._publish_batch_repo.update_status.call_args.kwargs["status"] == (
            "FAILED"
        )


class TestSkipDevice:
    async def test_marks_record_skipped_and_leaves_device_alone(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.get_by_device_id_and_publish_id.return_value = (
            _record()
        )
        svc._publish_record_repo.try_mark_skipped.return_value = True
        svc._resume_after_skip = AsyncMock()

        result = await svc.skip_device(
            tenant="t",
            publish_id=9,
            device_uuid="dev-1",
            operator="op",
            reason="arca broken",
        )

        assert result["already_skipped"] is False
        kwargs = svc._publish_record_repo.try_mark_skipped.call_args.kwargs
        assert kwargs["skip_operator"] == "op"
        assert kwargs["skip_reason"] == "arca broken"
        # The original failure text is preserved for diagnosis.
        assert "arca broken" in kwargs["result_message"]
        assert "Device start failed" in kwargs["result_message"]
        # Device row untouched, no PaaS.
        svc._device_repo.update_device.assert_not_called()
        svc._device_service.start_device.assert_not_called()
        svc._resume_after_skip.assert_awaited_once()

    async def test_idempotent_when_already_skipped(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.get_by_device_id_and_publish_id.return_value = _record(
            status=PublishRecordResult.SKIPPED.value
        )
        svc._resume_after_skip = AsyncMock()

        result = await svc.skip_device(
            tenant="t", publish_id=9, device_uuid="dev-1", operator="op", reason="r"
        )

        assert result["already_skipped"] is True
        svc._publish_record_repo.try_mark_skipped.assert_not_called()
        svc._resume_after_skip.assert_not_awaited()

    async def test_lost_cas_is_treated_as_done(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.get_by_device_id_and_publish_id.return_value = (
            _record()
        )
        svc._publish_record_repo.try_mark_skipped.return_value = False
        svc._resume_after_skip = AsyncMock()

        result = await svc.skip_device(
            tenant="t", publish_id=9, device_uuid="dev-1", operator="op", reason="r"
        )

        assert result["already_skipped"] is True
        svc._resume_after_skip.assert_not_awaited()

    @pytest.mark.parametrize(
        "setup, match",
        [
            ("publish_missing", "PUBLISH_NOT_FOUND"),
            ("publish_terminal", "PUBLISH_TERMINAL"),
            ("device_missing", "DEVICE_NOT_IN_PUBLISH"),
            ("record_missing", "DEVICE_NOT_IN_PUBLISH"),
            ("not_failed", "RECORD_NOT_FAILED"),
            ("cleanup", "RECORD_NOT_FAILED"),
        ],
    )
    async def test_preconditions(self, env, setup, match):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = (
            None
            if setup == "publish_missing"
            else _publish(status="SUCCESS" if setup == "publish_terminal" else "FAILED")
        )
        svc._device_repo.get_by_device_uuid.return_value = (
            None if setup == "device_missing" else MagicMock(id=11)
        )
        svc._publish_record_repo.get_by_device_id_and_publish_id.return_value = (
            None
            if setup == "record_missing"
            else _record(
                status="SUCCESS" if setup == "not_failed" else "FAILED",
                result_message=STAGE_CLEANUP_MESSAGE,
                extra={"cleanup_reason": "stage_failed"}
                if setup == "cleanup"
                else None,
            )
        )

        with pytest.raises(ValueError, match=match):
            await svc.skip_device(
                tenant="t",
                publish_id=9,
                device_uuid="dev-1",
                operator="op",
                reason="r",
            )


class TestResumeAfterSkip:
    async def test_rolls_back_cleanup_records_and_reopens_batches(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.list_by_publish_id.return_value = [
            _record(id=1, status="SKIPPED"),
            _cleanup_record(id=2),
            _cleanup_record(id=3),
        ]
        svc._publish_batch_repo.list_by_publish_id.return_value = [
            MagicMock(id=5, status="FAILED"),
            MagicMock(id=6, status="COMPLETED"),
        ]
        svc._publish_repo.update_status.return_value = True
        svc._check_batch_completion = AsyncMock()

        await svc._resume_after_skip(tenant="t", publish_id=9, operator="op")

        rolled = [
            c.kwargs["record_id"]
            for c in svc._publish_record_repo.update_result.call_args_list
        ]
        assert rolled == [2, 3], "only cleanup records are rolled back"
        for c in svc._publish_record_repo.update_result.call_args_list:
            assert c.kwargs["result_status"] == PublishRecordResult.PENDING.value
            assert c.kwargs["result_message"] is None
        # Cleanup marker cleared so the record is no longer special.
        for c in svc._publish_record_repo.update_extra_config.call_args_list:
            assert "cleanup_reason" not in c.kwargs["extra_config"]

        reopened = [
            c.kwargs["batch_id"]
            for c in svc._publish_batch_repo.update_status.call_args_list
        ]
        assert reopened == [5], "completed batches must not be re-opened"

        assert svc._publish_repo.update_status.call_args.kwargs == {
            "publish_id": 9,
            "tenant": "t",
            "env": "test",
            "status": "ACTIVE",
            "modifier": "op",
            "expected_status": "FAILED",
        }
        svc._check_batch_completion.assert_awaited()

    async def test_noop_when_publish_not_failed(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish(status="ACTIVE")
        svc._check_batch_completion = AsyncMock()

        await svc._resume_after_skip(tenant="t", publish_id=9, operator="op")

        svc._publish_record_repo.update_result.assert_not_called()
        svc._publish_repo.update_status.assert_not_called()
        svc._check_batch_completion.assert_not_awaited()

    async def test_lost_cas_does_not_redrive(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.list_by_publish_id.return_value = []
        svc._publish_batch_repo.list_by_publish_id.return_value = []
        svc._publish_repo.update_status.return_value = False
        svc._check_batch_completion = AsyncMock()

        await svc._resume_after_skip(tenant="t", publish_id=9, operator="op")

        svc._check_batch_completion.assert_not_awaited()


class TestSkipFailedDevices:
    async def test_skips_every_real_failure(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.list_by_publish_id.return_value = [
            _record(id=1),
            _record(id=2),
            _record(id=3, status="SUCCESS"),
            _cleanup_record(id=4),
        ]
        svc.skip_device = AsyncMock(
            side_effect=lambda **kw: {
                "record_id": int(kw["device_uuid"].split("-")[1]),
                "device_uuid": kw["device_uuid"],
            }
        )

        result = await svc.skip_failed_devices(
            tenant="t", publish_id=9, operator="op", reason="r"
        )

        assert result["requested"] == 2, "cleanup records are not offered"
        assert result["skipped_count"] == 2
        assert svc.skip_device.await_count == 2

    async def test_one_refusal_does_not_abort(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.list_by_publish_id.return_value = [
            _record(id=1),
            _record(id=2),
            _record(id=3),
        ]

        async def _side_effect(**kw):
            if kw["device_uuid"] == "dev-2":
                raise ValueError("RECORD_NOT_FAILED: gone")
            return {
                "record_id": int(kw["device_uuid"].split("-")[1]),
                "device_uuid": kw["device_uuid"],
            }

        svc.skip_device = AsyncMock(side_effect=_side_effect)

        result = await svc.skip_failed_devices(
            tenant="t", publish_id=9, operator="op", reason="r"
        )

        assert result["skipped_count"] == 2
        assert result["failed_count"] == 1
        assert result["failed"][0]["device_uuid"] == "dev-2"

    @pytest.mark.parametrize("status", ["SUCCESS", "REVOKED", "REJECTED"])
    async def test_terminal_publish_rejected(self, env, status):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish(status=status)
        with pytest.raises(ValueError, match="PUBLISH_TERMINAL"):
            await svc.skip_failed_devices(
                tenant="t", publish_id=9, operator="op", reason="r"
            )

    async def test_missing_publish_rejected(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = None
        with pytest.raises(ValueError, match="PUBLISH_NOT_FOUND"):
            await svc.skip_failed_devices(
                tenant="t", publish_id=9, operator="op", reason="r"
            )

    async def test_record_without_device_uuid_is_reported(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        rec = _record(id=1)
        rec.device_uuid = None
        svc._publish_record_repo.list_by_publish_id.return_value = [rec]
        svc.skip_device = AsyncMock()

        result = await svc.skip_failed_devices(
            tenant="t", publish_id=9, operator="op", reason="r"
        )

        assert result["failed_count"] == 1
        assert result["failed"][0]["error_code"] == "DEVICE_NOT_IN_PUBLISH"
        svc.skip_device.assert_not_awaited()

    async def test_terminal_refusal_stops_further_attempts(self, env):
        svc = _svc()
        svc._publish_repo.get_by_id.return_value = _publish()
        svc._publish_record_repo.list_by_publish_id.return_value = [
            _record(id=1),
            _record(id=2),
        ]
        svc.skip_device = AsyncMock(
            side_effect=ValueError("PUBLISH_TERMINAL: is SUCCESS")
        )

        result = await svc.skip_failed_devices(
            tenant="t", publish_id=9, operator="op", reason="r"
        )

        assert result["skipped_count"] == 0
        assert result["failed_count"] == 1
        assert svc.skip_device.await_count == 1
