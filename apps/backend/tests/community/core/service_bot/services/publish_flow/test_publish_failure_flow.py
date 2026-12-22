"""Failure capture uses the existing publication transition and stored queries."""
from copy import deepcopy
import json
import logging
from unittest.mock import AsyncMock, Mock

import pytest

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from tests.community.core.service_bot.services.test_publish_flow_service import (
    _make_publish_record, _svc_with_record,
)


def test_terminal_failure_snapshot_survives_refresh_and_preserves_cas(caplog):
    original = {"publish": {"online": 12}, "unrelated": {"keep": True}}
    row = _make_publish_record(status="online_pub", ext=deepcopy(original))
    service, publish_service = _svc_with_record(row)
    service.get_baas_publish_progress = Mock()
    service._publish_operation_repo.fail_by_workflow = Mock()
    progress = {"failed_devices": [{"device_id": 3, "result_message": json.dumps({"exit_code": 1, "stderr": "permission denied credential=private"})}]}
    with caplog.at_level(logging.INFO):
        result = service._handle_sync_failure(1, PublishStatus.ONLINE_PUB, row.ext, progress, 12)
    call = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert call["expected_ext"] == original
    assert call["ext"]["unrelated"] == original["unrelated"]
    assert call["ext"]["failure"]["code"] == "PERMISSION_DENIED"
    assert "private" not in str(call["ext"]["failure"])
    assert result.failure.workflow_id == "12"
    assert "publish.failure.captured" in caplog.text
    assert "private" not in caplog.text
    row.status = "failed"
    row.ext = call["ext"]
    described = service.describe_publish(1)
    assert described.failure == result.failure
    service.get_baas_publish_progress.assert_not_called()


def test_success_clears_current_failure_without_rewriting_other_ext():
    row = _make_publish_record(status="online_pub", ext={"failure": {"old": True}, "retry": True, "device_retry": {"workflow_id": 12}, "keep": True})
    service, publish_service = _svc_with_record(row)
    service._mark_previous_publish_superseded = Mock()
    service._activate_binding = Mock()
    service._destroy_verify_bot_after_online_success = Mock()
    service._refresh_provider_mcp_after_success = Mock()
    from agentclaw.community.core.service_bot.types import PublishStage
    service._handle_sync_success(1, row, PublishStage.ONLINE, row.ext, 12, {})
    ext = publish_service.update_publish_status_with_ext.call_args.kwargs["ext"]
    assert "failure" not in ext
    assert "device_retry" not in ext
    assert "retry" not in ext
    assert ext["keep"] is True


def test_engine_owned_backup_failure_returns_safe_current_operation():
    row = _make_publish_record(status="success", ext={"restart": {"engine": "aicoding", "operation_id": "a" * 32, "phase": "BACKING_UP", "status": "FAILED", "message": "private diagnostic"}})
    service, _ = _svc_with_record(row)
    service.get_baas_publish_progress = Mock()
    result = service.sync_restart_progress(1)
    assert result.failure.code == "BACKUP_FAILED"
    assert result.failure.operation_id == "a" * 32
    assert result.status == "success"
    assert "private" not in result.model_dump_json()
    service.get_baas_publish_progress.assert_not_called()


def test_late_restart_success_cannot_erase_new_workflow_failure():
    from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import from_progress

    old_record = _make_publish_record(status="success", ext={"restart": {"online": 12}})
    service, _ = _svc_with_record(old_record)
    service._publish_operation_repo.get_latest_by_kind = Mock(return_value=None)
    service.get_baas_publish_progress = Mock(return_value={"status": "SUCCESS"})
    service._activate_binding = Mock()
    service._refresh_provider_mcp_after_success = Mock()
    latest = {"restart": {"online": 13}, "unrelated": {"keep": True}}
    failure = from_progress({"failed_devices": [{"device_id": 3, "result_message": "Callback timed out"}]}, "success", latest, 13)
    latest["failure"] = failure.model_dump(mode="json")
    expected_failure = deepcopy(latest["failure"])
    # The original status read selected workflow 12. A fresh ext read during
    # its success cleanup now belongs to the newly failed workflow 13.
    service._mutate_and_update_ext = Mock(side_effect=lambda *, publish_id, mutator: mutator(latest))

    result = service.sync_restart_progress(1)

    assert result.status == "success"
    assert latest["failure"] == expected_failure
    assert latest["restart"]["online"] == 13
    assert latest["unrelated"] == {"keep": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [False, True])
async def test_online_retry_clears_failure_in_rollback_without_changing_dispatch(restart):
    ext = {"source_status": "online_pub", "failure": {"old": True}, "keep": True}
    if restart:
        ext["restart"] = {"online": 12}
    row = _make_publish_record(status="failed", ext=deepcopy(ext))
    task_queue = Mock()
    service, publish_service = _svc_with_record(row, task_queue_service=task_queue)
    service.execute_restart = AsyncMock(return_value={"success": True})

    result = await service.retry(1, "op")

    call = publish_service.update_publish_status_with_ext.call_args.kwargs
    assert call["expected_ext"] == ext
    assert "failure" not in call["ext"]
    assert call["ext"]["keep"] is True
    if restart:
        assert call["ext"]["restart"] == {"online": 12}
        assert call["ext"]["retry"] is True
        service.execute_restart.assert_awaited_once()
        assert result.action == "restart"
    else:
        assert "retry" not in call["ext"]
        service.execute_restart.assert_not_awaited()
        assert task_queue.enqueue.call_args.args[0] == "service_bot.publish.online_release"
        assert result.action == "process"
