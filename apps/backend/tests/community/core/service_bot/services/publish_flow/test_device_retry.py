"""Device retry preserves the workflow and fences Backend state recovery."""
import copy
from unittest.mock import Mock

import pytest

from agentclaw.community.core.service_bot.repository.models import PublishStatus
from agentclaw.community.core.service_bot.services.bot_publish_service import PublishNotFoundError
from agentclaw.community.core.service_bot.services.publish_flow.errors import PublishFlowServiceError
from tests.community.core.service_bot.services.test_publish_flow_service import _make_publish_record, _pf, _arca_router
from tests.community.core.service_bot.services.test_baas_service_retry_failed_devices import result


def make_flow(source=PublishStatus.ONLINE_PUB, **extra):
    ext = {"source_status": source.value, "publish": {"verify": 80, "online": 81}, "binding": {"verify": 180, "online": 181}, **extra}
    record = _make_publish_record(status="failed", ext=ext)
    pub = Mock()
    pub.get_device_binding_by_id.return_value = None
    pub.get_publish_by_id.side_effect = lambda _: copy.deepcopy(record)

    def update(**kw):
        if record.status != kw["source_status"].value or record.ext != kw["expected_ext"]:
            raise PublishNotFoundError("concurrent change")
        record.status = kw["target_status"].value
        record.ext = copy.deepcopy(kw["ext"])
        return copy.deepcopy(record)
    pub.update_publish_status_with_ext.side_effect = update
    baas = Mock()
    baas.retry_failed_publish_devices.return_value = result()
    build = Mock()
    flow = _pf(pub, build, baas, Mock(), _arca_router(build))
    return flow, record, baas


def test_regular_retry_preserves_workflow_and_clears_stale_restart_flag():
    flow, record, baas = make_flow(retry=True, restart={"online": 70})
    value = flow.retry_failed_devices(1, operator="staff")
    assert value["publication_id"] == 1
    assert value["baas_publish_id"] == 81
    assert record.status == "online_pub"
    assert "retry" not in record.ext
    assert record.ext["publish"]["online"] == 81
    assert record.ext["device_retry"]["accepted"] == result()["accepted"]
    baas.retry_failed_publish_devices.assert_called_once_with(81, operator="staff", max_manual_retries=3)
    assert flow._task_queue_service.enqueue.call_args.args[0] == "service_bot.publish.progress_poll"
    baas.restart_bot.assert_not_called()


def test_zero_accepted_does_not_restore_backend():
    flow, record, baas = make_flow()
    baas.retry_failed_publish_devices.return_value = {**result(), "accepted": [], "accepted_count": 0}
    assert flow.retry_failed_devices(1, operator="staff")["accepted_count"] == 0
    assert record.status == "failed"
    flow._task_queue_service.enqueue.assert_not_called()


@pytest.mark.parametrize("source", [PublishStatus.BUILDING, PublishStatus.BUILT])
def test_build_failure_is_not_device_retry(source):
    flow, _, baas = make_flow(source)
    with pytest.raises(PublishFlowServiceError):
        flow.retry_failed_devices(1, operator="staff")
    baas.retry_failed_publish_devices.assert_not_called()


def test_accepted_then_cas_conflict_never_reposts():
    flow, record, baas = make_flow()
    def accepted(*args, **kwargs):
        record.status = "draft"
        return result()
    baas.retry_failed_publish_devices.side_effect = accepted
    value = flow.retry_failed_devices(1, operator="staff")
    assert value["coordination_status"] == "failed"
    assert value["accepted_count"] == 1
    assert record.status == "draft"
    assert baas.retry_failed_publish_devices.call_count == 1


def test_accepted_then_enqueue_failure_is_explicit_and_not_reposted():
    flow, record, baas = make_flow()
    flow._task_queue_service.enqueue.side_effect = RuntimeError("queue unavailable")
    value = flow.retry_failed_devices(1, operator="staff")
    assert value["coordination_status"] == "failed"
    assert record.ext["device_retry"]["baas_publish_id"] == 81
    assert baas.retry_failed_publish_devices.call_count == 1


def test_failed_workflow_with_accepted_processing_device_remains_in_progress():
    flow, record, baas = make_flow()
    flow.retry_failed_devices(1, operator="staff")
    baas.get_publish_progress.return_value = {"status": "FAILED", "device_details": [{"devices": [
        {"device_uuid": "DEVICE-a", "result_status": "PROCESSING", "publish_manual_retry_count": 1}]}]}
    value = flow.advance_publish_progress(1)
    assert value.status == PublishStatus.ONLINE_PUB
    assert value.data["status"] == "PROCESSING"
    assert record.status == "online_pub"


def test_retry_deadline_does_not_reset_on_progress_queries():
    flow, record, baas = make_flow()
    flow.retry_failed_devices(1, operator="staff")
    record.ext["device_retry"]["deadline_at"] = 0
    baas.get_publish_progress.return_value = {"status": "FAILED", "device_details": [{"devices": [
        {"device_uuid": "DEVICE-a", "result_status": "PROCESSING", "publish_manual_retry_count": 1}]}]}
    value = flow.advance_publish_progress(1)
    assert value.status == PublishStatus.FAILED
    assert "device_retry" not in record.ext


def test_verify_retry_reaches_success_and_clears_attempt_marker():
    flow, record, baas = make_flow(PublishStatus.VALIDATE_PUB)
    baas.retry_failed_publish_devices.return_value = {**result(), "publish_id": 80}
    flow.retry_failed_devices(1, operator="staff")
    baas.get_publish_progress.return_value = {"status": "SUCCESS", "device_details": []}
    value = flow.advance_publish_progress(1)
    assert value.status == PublishStatus.VALIDATING
    assert record.status == "validating"
    assert "device_retry" not in record.ext
    assert "retry" not in record.ext


def test_stable_restart_retry_waits_and_then_clears_restart_marker():
    flow, record, baas = make_flow(PublishStatus.SUCCESS, restart={"online": 82})
    baas.retry_failed_publish_devices.return_value = {**result(), "publish_id": 82}
    flow.retry_failed_devices(1, operator="staff")
    assert record.status == "success"
    assert record.ext["restart"]["restarting"] is True
    assert flow._task_queue_service.enqueue.call_args.args[0] == "service_bot.publish.restart_poll"
    baas.get_publish_progress.return_value = {"status": "FAILED", "device_details": [{"devices": [
        {"device_uuid": "DEVICE-a", "result_status": "PROCESSING", "publish_manual_retry_count": 1}]}]}
    value = flow.sync_restart_progress(1)
    assert value.data["status"] == "PROCESSING"
    assert record.status == "success"
    def mutate(pid, fn):
        fn(record.ext)
        return copy.deepcopy(record)
    flow._publish_service.mutate_publish_ext.side_effect = mutate
    baas.get_publish_progress.return_value = {"status": "SUCCESS", "device_details": []}
    value = flow.sync_restart_progress(1)
    assert value.data["status"] == "SUCCESS"
    assert "device_retry" not in record.ext
    assert not record.ext["restart"].get("restarting")


def test_retry_finishes_as_failed_when_accepted_devices_fail_again():
    flow, record, baas = make_flow()
    flow.retry_failed_devices(1, operator="staff")
    baas.get_publish_progress.return_value = {"status": "FAILED", "failed_devices": [{"device_uuid": "DEVICE-a"}],
        "device_details": [{"devices": [{"device_uuid": "DEVICE-a", "result_status": "FAILED", "publish_manual_retry_count": 1}]}]}
    value = flow.advance_publish_progress(1)
    assert value.status == PublishStatus.FAILED
    assert record.status == "failed"
    assert "device_retry" not in record.ext
