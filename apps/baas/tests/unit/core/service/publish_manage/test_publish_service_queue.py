"""Tests for the publish queue: DESTROY accepted during an in-flight publish.

A DELETE that arrives while another publish for the same Bot is still running
used to be refused with ``PublishConflictError`` (HTTP 409). The caller has no
other way to remove the Bot, so the refusal leaked an arca sandbox: the
in-flight CREATE started the sandbox afterwards and nothing owned it any more.

The queue replaces that refusal: the DESTROY is created normally but carries
``extra_config["wait_for_publish_id"]`` and is gated from executing until the
blocking publish reaches a terminal status. Covered here:

  - create: a DESTROY behind a running publish is queued, not refused; every
    other type mismatch still conflicts
  - gates: approve_stage / execute_stage never run a queued publish
  - release: the queue marker stamps DESTROYING and then executes
  - dispatch: a terminal blocker releases the waiters (auto-approved only)
  - sweeper: releases waiters after a restart and resolves stalled blockers
  - guards: complete_publish never resurrects a DESTROYING bot, and a create
    batch stops dispatching once its publish is terminal
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from secbaas.community.api.bot_manage import BotStatus
from secbaas.community.api.publish_manage import (
    PublishConflictError,
    PublishStatus,
    PublishType,
)
from secbaas.community.core.service.publish_manage import DefaultPublishService

_ENV_PATCH = (
    "secbaas.community.core.service.publish_manage._publish_service.get_current_env"
)


# ====================================================================
# Helpers
# ====================================================================


def _make_service() -> DefaultPublishService:
    return DefaultPublishService(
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


def _make_publish_record(
    *,
    id: int = 1,
    bot_id: int = 1,
    publish_type: str = "DESTROY",
    status: str = "PENDING",
    extra_config: dict | None = None,
    tenant: str = "test_tenant",
    gmt_modified: datetime | None = None,
) -> MagicMock:
    rec = MagicMock()
    rec.id = id
    rec.bot_id = bot_id
    rec.publish_type = publish_type
    rec.status = status
    rec.extra_config = extra_config or {}
    rec.tenant = tenant
    rec.creator = "user1"
    rec.modifier = "user1"
    rec.gmt_create = datetime.now()
    rec.gmt_modified = gmt_modified or datetime.now()
    rec.domain = "test_domain"
    rec.replica_desired = None
    return rec


def _make_bot_record(*, id: int = 1, bot_uuid: str = "bot-uuid-1") -> MagicMock:
    bot = MagicMock()
    bot.id = id
    bot.bot_uuid = bot_uuid
    bot.status = BotStatus.ACTIVE.value
    bot.domain = "test_domain"
    bot.template_uuid = "tpl-1"
    bot.replica_desired = 1
    return bot


def _queued(**kwargs: Any) -> MagicMock:
    """A publish record queued behind publish 99, auto-approved."""
    extra = {
        "wait_for_publish_id": 99,
        "auto_approve": True,
        **kwargs.pop("extra_config", {}),
    }
    return _make_publish_record(extra_config=extra, **kwargs)


# ====================================================================
# create_publish: queue instead of conflict
# ====================================================================


class TestCreatePublishQueue:
    @pytest.mark.asyncio
    async def test_destroy_is_queued_behind_running_publish(self):
        """DESTROY during an ACTIVE CREATE creates a queued publish, no 409."""
        svc = _make_service()
        bot = _make_bot_record()
        svc._bot_service.get_bot = AsyncMock(return_value=bot)
        svc._bot_repo.list_by_bot_uuid.return_value = [bot]

        blocker = _make_publish_record(
            id=99, publish_type="CREATE", status="ACTIVE", gmt_modified=datetime.now()
        )
        svc._publish_repo.list_active_by_bot_ids.return_value = [blocker]
        svc._publish_repo.now.return_value = datetime.now()
        # Not an orphan: it already has batches, so the classifier falls
        # through to the type-mismatch branch.
        existing_batch = MagicMock()
        existing_batch.status = "ACTIVE"
        existing_batch.stage = "PROD_FIRST_BATCH"
        svc._publish_batch_repo.list_by_publish_id.return_value = [existing_batch]
        svc._publish_repo.insert_publish.return_value = 100
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=100,
            status="PENDING",
            extra_config={"wait_for_publish_id": 99, "auto_approve": True},
        )
        svc._device_repo.list_by_bot_id.return_value = []
        svc._bot_repo.get_by_id.return_value = bot
        svc._publish_batch_repo.insert_batch.return_value = 1
        svc._publish_batch_repo.get_by_id.return_value = MagicMock()

        with patch(_ENV_PATCH, return_value="dev"):
            response = await svc.create_publish(
                tenant="test_tenant",
                bot_id=1,
                publish_type=PublishType.DESTROY,
                operator="user1",
                request_id="req-id-12345678901234567890",
            )

        assert response.publish_type == "DESTROY"
        insert_kwargs = svc._publish_repo.insert_publish.call_args.kwargs
        # Created normally — same status as any other new publish.
        assert insert_kwargs["status"] == PublishStatus.PENDING.value
        assert insert_kwargs["extra_config"]["wait_for_publish_id"] == 99

    @pytest.mark.asyncio
    async def test_scale_up_still_conflicts_with_running_publish(self):
        """Only DESTROY is queued; another type mismatch keeps the 409."""
        svc = _make_service()
        bot = _make_bot_record()
        svc._bot_service.get_bot = AsyncMock(return_value=bot)
        svc._bot_repo.list_by_bot_uuid.return_value = [bot]

        blocker = _make_publish_record(
            id=99, publish_type="CREATE", status="ACTIVE", gmt_modified=datetime.now()
        )
        svc._publish_repo.list_active_by_bot_ids.return_value = [blocker]
        svc._publish_repo.now.return_value = datetime.now()
        svc._publish_batch_repo.list_by_publish_id.return_value = [MagicMock()]

        with patch(_ENV_PATCH, return_value="dev"):
            with pytest.raises(PublishConflictError):
                await svc.create_publish(
                    tenant="test_tenant",
                    bot_id=1,
                    publish_type=PublishType.SCALE_UP,
                    operator="user1",
                    request_id="req-id-12345678901234567890",
                )

        svc._publish_repo.insert_publish.assert_not_called()


# ====================================================================
# Gates: a queued publish must not execute
# ====================================================================


class TestQueuedPublishGates:
    @pytest.mark.asyncio
    async def test_approve_does_not_execute_while_blocker_running(self):
        svc = _make_service()
        publish = _queued(id=100)
        bot = _make_bot_record()
        svc._get_publish_and_bot_record = MagicMock(return_value=(publish, bot))
        svc._refresh_publish_response = AsyncMock(return_value="pending-response")
        svc._auto_execute_stages = AsyncMock()
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99, publish_type="CREATE", status="ACTIVE"
        )

        with patch(_ENV_PATCH, return_value="dev"):
            result = await svc.approve_stage(
                tenant="test_tenant",
                publish_id=100,
                operator="user1",
                _called_internally=True,
            )

        assert result == "pending-response"
        svc._publish_repo.update_status.assert_not_called()
        svc._auto_execute_stages.assert_not_awaited()
        # Still ACTIVE: the Bot is being created, nothing is being destroyed.
        svc._bot_repo.update_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_approve_releases_queue_and_stamps_destroying(self):
        svc = _make_service()
        publish = _queued(id=100)
        bot = _make_bot_record()
        svc._get_publish_and_bot_record = MagicMock(return_value=(publish, bot))
        svc._refresh_publish_response = AsyncMock(return_value="active-response")
        svc._auto_execute_stages = AsyncMock()
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99, publish_type="CREATE", status="SUCCESS"
        )

        with patch(_ENV_PATCH, return_value="dev"):
            result = await svc.approve_stage(
                tenant="test_tenant",
                publish_id=100,
                operator="user1",
                _called_internally=True,
            )

        assert result == "active-response"
        svc._publish_repo.update_status.assert_called_once()
        assert (
            svc._publish_repo.update_status.call_args.kwargs["status"]
            == PublishStatus.ACTIVE.value
        )
        svc._bot_repo.update_status.assert_called_once()
        assert (
            svc._bot_repo.update_status.call_args.kwargs["status"]
            == BotStatus.DESTROYING.value
        )
        svc._auto_execute_stages.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_execute_stage_refuses_queued_publish(self):
        svc = _make_service()
        publish = _queued(id=100, status="ACTIVE")
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99, publish_type="CREATE", status="APPROVING"
        )

        with patch(_ENV_PATCH, return_value="dev"):
            result = await svc.execute_stage(
                tenant="test_tenant",
                publish_id=100,
                operator="user1",
                publish_record=publish,
                current_stage=None,
                batches=None,
            )

        assert result.success is False
        assert result.timeout_reached is False
        svc._device_service.destroy_device_by_uuid.assert_not_called()


# ====================================================================
# Dispatch: release the waiters of a terminal blocker
# ====================================================================


class TestDispatchQueuedPublishes:
    @pytest.mark.asyncio
    async def test_releases_auto_approved_waiter_only(self):
        svc = _make_service()
        blocker = _make_publish_record(id=99, publish_type="CREATE", status="SUCCESS")
        bot = _make_bot_record()
        waiter = _queued(id=100)
        manual = _queued(id=101, extra_config={"auto_approve": False})
        svc._publish_repo.get_by_id.return_value = blocker
        svc._bot_repo.get_by_id_including_deleted.return_value = bot
        svc._bot_repo.list_by_bot_uuid_including_deleted.return_value = [bot]
        svc._publish_repo.list_active_by_bot_ids.return_value = [waiter, manual]
        svc.approve_stage = AsyncMock()

        released = await svc._dispatch_publishes_waiting_on(
            "test_tenant", "dev", 99, "user1"
        )

        assert released == 1
        svc.approve_stage.assert_awaited_once_with(
            tenant="test_tenant",
            publish_id=100,
            operator="user1",
            _called_internally=True,
        )

    @pytest.mark.asyncio
    async def test_no_dispatch_while_blocker_still_running(self):
        svc = _make_service()
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99, publish_type="CREATE", status="ACTIVE"
        )
        svc.approve_stage = AsyncMock()

        released = await svc._dispatch_publishes_waiting_on(
            "test_tenant", "dev", 99, "user1"
        )

        assert released == 0
        svc.approve_stage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_enumeration_failure_is_swallowed(self):
        """A dispatch failure must not fail the write that ended the blocker."""
        svc = _make_service()
        svc._publish_repo.get_by_id.side_effect = RuntimeError("db down")

        released = await svc._dispatch_publishes_waiting_on(
            "test_tenant", "dev", 99, "user1"
        )

        assert released == 0


# ====================================================================
# Sweeper: recovery path for a lost wake-up
# ====================================================================


class TestSweepWaitingPublishes:
    @pytest.mark.asyncio
    async def test_dispatches_when_blocker_is_terminal(self):
        svc = _make_service()
        waiter = _queued(id=100)
        svc._publish_repo.list_non_terminal.return_value = [waiter]
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99, publish_type="CREATE", status="SUCCESS"
        )
        svc.approve_stage = AsyncMock()

        counters = await svc.sweep_waiting_publishes(env="dev")

        assert counters == {"scanned": 1, "dispatched": 1, "resolved_blockers": 0}
        svc.approve_stage.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_leaves_waiter_queued_while_blocker_runs(self):
        svc = _make_service()
        waiter = _queued(id=100)
        svc._publish_repo.list_non_terminal.return_value = [waiter]
        svc._publish_repo.get_by_id.return_value = _make_publish_record(
            id=99,
            publish_type="CREATE",
            status="ACTIVE",
            gmt_modified=datetime.now(),
        )
        svc._publish_repo.now.return_value = datetime.now()
        svc.approve_stage = AsyncMock()

        counters = await svc.sweep_waiting_publishes(env="dev")

        assert counters["dispatched"] == 0
        svc.approve_stage.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_resolves_stalled_blocker_then_dispatches(self):
        svc = _make_service()
        waiter = _queued(id=100)
        stalled = _make_publish_record(
            id=99,
            publish_type="CREATE",
            status="ACTIVE",
            gmt_modified=datetime.now() - timedelta(hours=2),
        )
        svc._publish_repo.list_non_terminal.return_value = [waiter]
        svc._publish_repo.get_by_id.return_value = stalled
        svc._publish_repo.now.return_value = datetime.now()
        svc._resolve_stalled_publish = AsyncMock(return_value=True)
        svc.approve_stage = AsyncMock()

        counters = await svc.sweep_waiting_publishes(env="dev")

        assert counters["resolved_blockers"] == 1
        assert counters["dispatched"] == 1
        svc._resolve_stalled_publish.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_ignores_non_queued_publishes(self):
        svc = _make_service()
        svc._publish_repo.list_non_terminal.return_value = [
            _make_publish_record(id=5, publish_type="CREATE", status="ACTIVE")
        ]
        svc.approve_stage = AsyncMock()

        counters = await svc.sweep_waiting_publishes(env="dev")

        assert counters["scanned"] == 0
        svc.approve_stage.assert_not_awaited()


# ====================================================================
# Guards around the queue window
# ====================================================================


class TestQueueWindowGuards:
    @pytest.mark.asyncio
    async def test_complete_publish_does_not_resurrect_destroying_bot(self):
        """A late ACTIVE write must not erase a DESTROY accepted meanwhile."""
        svc = _make_service()
        publish = _make_publish_record(
            id=100, publish_type="SCALE_UP", status="ACTIVE", bot_id=7
        )
        bot = _make_bot_record(id=7)
        bot.status = BotStatus.DESTROYING.value
        svc._get_publish_and_bot_record = MagicMock(return_value=(publish, bot))
        svc._check_stage_advancement = AsyncMock()
        svc._refresh_publish_response = AsyncMock(return_value="ok")

        with patch(_ENV_PATCH, return_value="dev"):
            await svc.complete_publish(
                tenant="test_tenant", publish_id=100, operator="user1"
            )

        svc._bot_repo.update_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_batch_stops_when_publish_became_terminal(self):
        """No sandbox may be started for a publish that already ended."""
        from secbaas.community.api.publish_manage import PublishRecordResult

        svc = _make_service()
        publish = _make_publish_record(id=100, publish_type="CREATE", status="ACTIVE")
        bot = _make_bot_record()

        record_one = MagicMock()
        record_one.id = 11
        record_one.device_id = 21
        record_two = MagicMock()
        record_two.id = 12
        record_two.device_id = 22
        svc._publish_record_repo.list_by_publish_id_and_batch_id.return_value = [
            record_one,
            record_two,
        ]
        device_one = MagicMock()
        device_one.id = 21
        device_one.device_uuid = "dev-21"
        device_two = MagicMock()
        device_two.id = 22
        device_two.device_uuid = "dev-22"
        svc._device_repo.get_by_ids.return_value = {21: device_one, 22: device_two}

        terminated = _make_publish_record(
            id=100, publish_type="CREATE", status="FAILED"
        )
        svc._publish_repo.get_by_id.return_value = terminated

        batch = MagicMock()
        batch.id = 1
        batch.batch_index = 0
        batch.batch_capacity = 2

        with patch(_ENV_PATCH, return_value="dev"):
            result = await svc._execute_create_batch(
                tenant="test_tenant",
                publish_id=100,
                batch=batch,
                operator="user1",
                publish_record=publish,
                bot_record=bot,
            )

        assert result.success is False
        assert result.failed_count == 2
        assert result.processed_count == 0
        svc._device_service.start_device.assert_not_called()
        statuses = [
            call.kwargs["result_status"]
            for call in svc._publish_record_repo.update_result.call_args_list
        ]
        assert statuses == [
            PublishRecordResult.FAILED.value,
            PublishRecordResult.FAILED.value,
        ]
