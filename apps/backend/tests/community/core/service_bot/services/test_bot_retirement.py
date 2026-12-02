import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.service_bot.errors import BotRetirementError
from agentclaw.community.core.service_bot.services.bot_retirement import (
    BotRetirementLifecycle, BotRetirementService, LEGACY_RETIRE_TASK, RETIRE_TASK,
)
from agentclaw.community.core.task_queue.services.registry import HandlerRegistry
from agentclaw.community.core.task_queue.types import Complete, Fail, Reschedule, TaskRecord, TaskStatus
from agentclaw.community.di.config import TaskQueueConfig, TaskQueueWorkerConfig
from agentclaw.community.utils.avernet_tenant import get_current_avernet_tenant
from agentclaw.community.utils.env_utils import get_current_env


@pytest.fixture
def ops(monkeypatch):
    monkeypatch.setattr(
        "agentclaw.community.core.service_bot.services.bot_retirement.super_admin",
        lambda: frozenset({"admin"}),
    )
    service = BotRetirementService(
        bots=Mock(), lifecycle=Mock(), publications=Mock(), publish=Mock(),
        flow=Mock(), approval=Mock(), queue=Mock(), tasks=Mock(),
        config=TaskQueueConfig(), worker_config=TaskQueueWorkerConfig(enabled=True),
    )
    service.bots.get_by_id_and_owner.return_value = {
        "id": 8, "bot_id": "target", "owner_id": "owner", "bot_type": "personal", "status": "ACTIVE",
    }
    service.lifecycle.delete_bot.return_value = True
    service.publish.offline_publish = AsyncMock(return_value={"success": True})
    service.flow.execute_offline_destroy = AsyncMock(return_value={"success": True})
    service.approval.check_and_process_offline_approval = AsyncMock(
        return_value=SimpleNamespace(should_approval=False, status="SKIP"),
    )
    return service


def payload(*, delete_after_offline=False):
    return {"bot_id": "target", "owner_id": "owner", "bot_pk": 8,
            "actor_id": "admin", "reason": "retired", "tenant": get_current_avernet_tenant(),
            "delete_after_offline": delete_after_offline}


def record(status="draft", *, bindings=None, record_id=1):
    return SimpleNamespace(id=record_id, version=1, status=status,
                           ext={"binding": bindings or {}})


def service_bot(ops, records):
    ops.bots.get_by_id_and_owner.return_value["bot_type"] = "service"
    ops.publications.list_retirement_candidates.return_value = records


def task(**overrides):
    fields = dict(id=4, task_type=RETIRE_TASK, payload=payload(), status=TaskStatus.PENDING,
                  deadline_at=datetime(2030, 1, 1), run_at=None, claimed_by=None,
                  lease_expires_at=None, attempts=0, last_error=None,
                  env=get_current_env(), app=TaskQueueConfig().app)
    return TaskRecord(**(fields | overrides))


def test_non_admin_cannot_submit_or_read_or_execute(ops):
    for call in (
        lambda: ops.submit(actor_id="owner", bot_id="target", owner_id="owner", reason="x"),
        lambda: ops.status(actor_id="owner", operation_id=4),
        lambda: ops.step(payload() | {"actor_id": "owner"}),
    ):
        with pytest.raises(BotRetirementError) as exc:
            call()
        assert exc.value.status_code == 403
    ops.bots.get_by_id_and_owner.assert_not_called()
    ops.queue.enqueue.assert_not_called()


def test_disabled_worker_refuses_before_enqueue(ops):
    ops.worker_config = TaskQueueWorkerConfig(enabled=False)
    with pytest.raises(BotRetirementError, match="disabled"):
        ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="x")
    ops.queue.enqueue.assert_not_called()


def test_different_bot_cannot_fill_shared_queue_with_more_retirements(ops):
    ops.queue.enqueue.return_value = (task(payload=payload() | {"bot_pk": 99}), False)
    with pytest.raises(BotRetirementError, match="already active"):
        ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="retired")
    ops.lifecycle.delete_bot.assert_not_called()


def test_submit_only_enqueues_deduplicated_exact_address_and_audits_real_actor(ops):
    ops.queue.enqueue.return_value = (task(), True)
    result = ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="retired")
    assert result["status"] == "PENDING"
    assert result["actor_id"] == "admin"
    args, kwargs = ops.queue.enqueue.call_args
    assert args == (RETIRE_TASK, payload() | {"bot_type": "personal"})
    assert kwargs["idempotency_key"].startswith("admin-retire:")
    ops.lifecycle.delete_bot.assert_not_called()
    ops.publish.offline_publish.assert_not_called()


def test_personal_uses_existing_delete_only(ops):
    assert isinstance(ops.step(payload()), Complete)
    ops.lifecycle.delete_bot.assert_called_once_with("target", "owner")
    ops.publish.offline_publish.assert_not_called()
    ops.publications.list_retirement_candidates.assert_not_called()


def test_recycled_personal_bot_can_be_deleted(ops):
    ops.bots.get_by_id_and_owner.return_value["status"] = "RECYCLED"
    assert isinstance(ops.step(payload()), Complete)
    ops.lifecycle.delete_bot.assert_called_once_with("target", "owner")


def test_large_history_is_refused_before_any_destructive_call(ops):
    service_bot(ops, [record(record_id=n) for n in range(101)])
    with pytest.raises(BotRetirementError, match="manual review"):
        ops.step(payload())
    ops.publish.offline_publish.assert_not_called()
    ops.flow.execute_offline_destroy.assert_not_called()
    ops.publish.delete_service_bot.assert_not_called()


@pytest.mark.parametrize("status", ["PENDING", "CREATING", "RESTARTING"])
def test_creation_or_restart_is_not_destroyed(ops, status):
    ops.bots.get_by_id_and_owner.return_value["status"] = status
    with pytest.raises(BotRetirementError, match="in progress"):
        ops.step(payload())
    ops.lifecycle.delete_bot.assert_not_called()


def test_desktop_is_not_sent_to_generic_delete(ops):
    ops.bots.get_by_id_and_owner.return_value["bot_type"] = "desktop"
    with pytest.raises(BotRetirementError, match="Only personal"):
        ops.step(payload())
    ops.lifecycle.delete_bot.assert_not_called()


@pytest.mark.parametrize("status", ["building", "validate_pub", "online_pub", "unknown"])
def test_inflight_publication_aborts_before_offline(ops, status):
    service_bot(ops, [record("success"), record(status)])
    with pytest.raises(BotRetirementError, match="in progress"):
        ops.step(payload())
    ops.publish.offline_publish.assert_not_called()


def test_service_runs_offline_then_strict_release_then_delete(ops):
    online = record("success", bindings={"online": 10})
    service_bot(ops, [online])
    assert isinstance(ops.step(payload(delete_after_offline=True)), Reschedule)
    ops.approval.check_and_process_offline_approval.assert_awaited_once_with(online, "admin")
    ops.publish.offline_publish.assert_awaited_once_with(1, operator_id="admin")
    ops.publish.delete_service_bot.assert_not_called()
    online.status = "released"
    service_bot(ops, [online, record(record_id=2)])
    binding = SimpleNamespace(status="ACTIVE", device_id="device")
    ops.publish.get_device_binding_by_id.return_value = binding
    assert isinstance(ops.step(payload(delete_after_offline=True)), Reschedule)
    ops.flow.execute_offline_destroy.assert_awaited_once_with(1, "online", operator="admin")
    ops.publish.delete_service_bot.assert_not_called()
    binding.status = "RELEASED"
    assert isinstance(ops.step(payload(delete_after_offline=True)), Complete)
    ops.publish.delete_service_bot.assert_called_once_with(2)


def test_offline_approval_waits_without_deletion(ops):
    service_bot(ops, [record("success")])
    ops.approval.check_and_process_offline_approval.return_value = SimpleNamespace(
        should_approval=True, status="PROCESSING",
    )
    assert isinstance(ops.step(payload()), Reschedule)
    ops.publish.offline_publish.assert_not_called()
    ops.publish.delete_service_bot.assert_not_called()


def test_denied_approval_is_not_automatically_resubmitted(ops):
    row = record("success")
    row.ext["approval"] = {"action": "offline", "status": "DISAGREED"}
    service_bot(ops, [row])
    with pytest.raises(BotRetirementError, match="not granted"):
        ops.step(payload())
    ops.approval.check_and_process_offline_approval.assert_not_called()


@pytest.mark.parametrize("status", ["PROCESSING", "AGREED"])
def test_existing_offline_approval_is_not_reopened(ops, status):
    row = record("success")
    row.ext["approval"] = {"action": "offline", "status": status}
    service_bot(ops, [row])
    assert isinstance(ops.step(payload()), Reschedule)
    ops.approval.check_and_process_offline_approval.assert_not_called()
    ops.publish.offline_publish.assert_not_called()


def test_strict_release_error_propagates_for_queue_retry_and_never_deletes(ops):
    service_bot(ops, [record(bindings={"verify": 11})])
    ops.publish.get_device_binding_by_id.return_value = SimpleNamespace(status="ACTIVE", device_id="d")
    ops.flow.execute_offline_destroy.side_effect = RuntimeError("provider unavailable")
    with pytest.raises(RuntimeError, match="provider unavailable"):
        ops.step(payload(delete_after_offline=True))
    ops.publish.delete_service_bot.assert_not_called()


def test_missing_binding_is_not_a_successful_cleanup(ops):
    service_bot(ops, [record(bindings={"verify": 11})])
    ops.publish.get_device_binding_by_id.return_value = None
    with pytest.raises(BotRetirementError, match="missing"):
        ops.step(payload(delete_after_offline=True))


def test_default_service_offline_keeps_draft_verify_and_eval(ops):
    online = record("success", bindings={"online": 10})
    draft = record(bindings={"verify": 11, "eval": 12}, record_id=2)
    service_bot(ops, [online, draft])
    assert isinstance(ops.step(payload()), Reschedule)
    online.status = "released"
    binding = SimpleNamespace(status="ACTIVE", device_id="device")
    ops.publish.get_device_binding_by_id.return_value = binding
    assert isinstance(ops.step(payload()), Reschedule)
    ops.flow.execute_offline_destroy.assert_awaited_once_with(1, "online", operator="admin")
    binding.status = "RELEASED"
    assert isinstance(ops.step(payload()), Complete)
    ops.publish.get_device_binding_by_id.assert_called_with(10)
    assert {c.args[0] for c in ops.publish.get_device_binding_by_id.call_args_list} == {10}
    ops.publish.delete_service_bot.assert_not_called()
    ops.lifecycle.delete_bot.assert_not_called()


def test_default_offline_does_not_rollback_verifying_or_require_a_draft(ops):
    service_bot(ops, [record("validating", bindings={"verify": 11})])
    assert isinstance(ops.step(payload()), Complete)
    ops.publish.offline_publish.assert_not_called()
    ops.publish.get_device_binding_by_id.assert_not_called()
    ops.publish.delete_service_bot.assert_not_called()
    service_bot(ops, [])
    assert isinstance(ops.step(payload()), Complete)


def test_explicit_delete_rolls_verification_back_then_deletes_draft(ops):
    verifying = record("validating", bindings={"verify": 11})
    service_bot(ops, [verifying])
    assert isinstance(ops.step(payload(delete_after_offline=True)), Reschedule)
    ops.publish.offline_publish.assert_awaited_once_with(1, operator_id="admin")
    ops.publish.delete_service_bot.assert_not_called()
    verifying.status = "draft"
    ops.publish.get_device_binding_by_id.return_value = SimpleNamespace(status="RELEASED")
    assert isinstance(ops.step(payload(delete_after_offline=True)), Complete)
    ops.publish.delete_service_bot.assert_called_once_with(1)


def test_only_delete_mode_checks_deletion_protections_for_service(ops):
    service_bot(ops, [record("success")])
    ops.queue.enqueue.return_value = (task(), True)
    ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="offline")
    ops.lifecycle.validate_delete_bot.assert_not_called()
    ops.queue.enqueue.return_value = (task(payload=payload(delete_after_offline=True)), True)
    ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="delete", delete_after_offline=True)
    ops.lifecycle.validate_delete_bot.assert_called_once_with("target", "owner")


@pytest.mark.parametrize("existing,requested", [(False, True), (True, False)])
def test_active_service_mode_cannot_be_changed(ops, existing, requested):
    service_bot(ops, [record("success")])
    ops.queue.enqueue.return_value = (task(payload=payload(delete_after_offline=existing)), False)
    with pytest.raises(BotRetirementError, match="different deletion mode"):
        ops.submit(actor_id="admin", bot_id="target", owner_id="owner", reason="x", delete_after_offline=requested)
    ops.publish.delete_service_bot.assert_not_called()


def test_legacy_service_payload_never_implicitly_deletes(ops):
    service_bot(ops, [record()])
    legacy = payload()
    legacy.pop("delete_after_offline")
    assert isinstance(ops.step(legacy), Complete)
    ops.publish.delete_service_bot.assert_not_called()


@pytest.mark.asyncio
async def test_versioned_dispatch_prevents_old_workers_from_running_new_offline_jobs(ops):
    service_bot(ops, [record()])
    registry = HandlerRegistry()
    lifecycle = BotRetirementLifecycle(registry, lambda: ops)
    await lifecycle.bootstrap()
    assert RETIRE_TASK != "service_bot.admin.retire"
    legacy = payload()
    legacy.pop("delete_after_offline")
    assert isinstance(await asyncio.to_thread(registry.get(LEGACY_RETIRE_TASK).handle, legacy), Complete)
    ops.publish.delete_service_bot.assert_not_called()


@pytest.mark.parametrize("delete_after_offline", [False, True])
def test_personal_deletion_is_unchanged_for_both_flag_values(ops, delete_after_offline):
    assert isinstance(ops.step(payload(delete_after_offline=delete_after_offline)), Complete)
    ops.lifecycle.delete_bot.assert_called_once_with("target", "owner")


def test_service_to_personal_conversion_cannot_turn_offline_into_delete(ops):
    with pytest.raises(BotRetirementError, match="type changed"):
        ops.step(payload() | {"bot_type": "service"})
    ops.lifecycle.delete_bot.assert_not_called()
    ops.publish.delete_service_bot.assert_not_called()


@pytest.mark.parametrize("field,value", [("id", 9), ("owner_id", "other")])
def test_replacement_or_handoff_never_follows_new_target(ops, field, value):
    if field == "id":
        ops.bots.get_by_id_and_owner.return_value["id"] = value
    else:
        ops.bots.get_by_id_and_owner.return_value = None
        ops.bots.get_by_id.return_value = {"owner_id": value}
    with pytest.raises(BotRetirementError, match="changed"):
        ops.step(payload())
    ops.lifecycle.delete_bot.assert_not_called()


def test_already_deleted_is_complete(ops):
    ops.bots.get_by_id_and_owner.return_value = None
    ops.bots.get_by_id.return_value = None
    assert isinstance(ops.step(payload()), Complete)


@pytest.mark.parametrize("override", [
    {"task_type": "different"}, {"env": "different"}, {"app": "different"},
    {"payload": payload() | {"tenant": "different"}},
])
def test_status_cannot_read_another_queue_scope(ops, override):
    ops.tasks.get_by_id.return_value = task(**override)
    with pytest.raises(BotRetirementError) as exc:
        ops.status(actor_id="admin", operation_id=4)
    assert exc.value.status_code == 404


def test_handler_marks_policy_refusal_failed_but_keeps_io_errors_retryable(ops):
    service_bot(ops, [record("building")])
    handler = BotRetirementLifecycle(Mock(), lambda: ops)
    assert isinstance(handler.handle(payload()), Fail)
    ops.bots.get_by_id_and_owner.side_effect = RuntimeError("db down")
    with pytest.raises(RuntimeError, match="db down"):
        handler.handle(payload())
