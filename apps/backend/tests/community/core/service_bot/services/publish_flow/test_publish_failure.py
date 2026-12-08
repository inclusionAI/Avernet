"""Publication errors are durable, bounded facts rather than provider logs."""
from datetime import datetime
from types import SimpleNamespace
import json

import pytest

from agentclaw.community.core.service_bot.services.publish_flow.publish_failure import (
    from_exception, from_progress, project_failure,
)


def test_progress_keeps_executed_and_never_executed_outcomes_without_credentials():
    progress = {"failed_devices": [
        {"device_uuid": "DEVICE-one", "result_message": json.dumps({
            "exit_code": 1, "stderr": "rsync failed Authorization: secret-value", "stdout": "secret-value",
        })},
        {"device_uuid": "DEVICE-two", "result_message": "Publish marked as FAILED before this record could be processed"},
    ]}
    failure = from_progress(progress, "online_pub", {"publish": {"online": 71}}, 71)
    assert failure.code == "FILE_SYNC_FAILED"
    assert failure.failed_count == 2
    assert [d.execution for d in failure.devices] == ["executed", "not_executed"]
    assert failure.devices[0].exit_code == 1
    assert "secret-value" not in failure.model_dump_json()
    assert failure.workflow_id == "71"


@pytest.mark.parametrize("message", [None, "", "{broken", "provider-private-host token=secret", "[]"])
def test_legacy_missing_or_malformed_results_are_unknown(message):
    failure = from_progress({"failed_devices": [{"device_id": 3, "result_message": message}]}, "validate_pub", {}, 12)
    assert failure.devices[0].code == "DEPLOYMENT_FAILED"
    assert failure.devices[0].execution == "unknown"
    assert failure.devices[0].exit_code is None
    assert "provider-private" not in failure.model_dump_json()


def test_synthetic_negative_exit_is_not_presented_as_real_script_exit():
    failure = from_progress({"failed_devices": [{"device_id": 3, "result_message": json.dumps({"exit_code": -1, "message": "Hook failed"})}]}, "online_pub", {}, 12)
    assert failure.devices[0].exit_code is None
    assert failure.devices[0].execution == "unknown"
    assert failure.devices[0].code == "DEPLOYMENT_FAILED"


def test_timeout_is_distinct_and_details_are_bounded():
    failure = from_progress({"failed_devices": [{"device_id": i, "result_message": "Callback timed out"} for i in range(1, 24)]}, "success", {"restart": {"online": 12}}, 12)
    assert failure.code == "TIMEOUT"
    assert failure.action == "restart_publish"
    assert failure.failed_count == 23
    assert len(failure.devices) == 20
    assert failure.devices[0].exit_code is None


def test_build_failure_without_workflow_has_safe_message():
    failure = from_exception(RuntimeError("password=private"), "building", {})
    assert failure.code == "BUILD_FAILED"
    assert failure.workflow_id is None
    assert failure.step == "build"
    assert "private" not in failure.model_dump_json()


def test_current_failed_record_projects_snapshot_but_hides_other_workflow_and_success():
    ext = {"publish": {"online": 12}, "source_status": "online_pub"}
    failure = from_progress({}, "online_pub", ext, 12)
    ext["failure"] = failure.model_dump(mode="json")
    record = SimpleNamespace(status="failed", ext=ext, gmt_modified=datetime(2026, 12, 8))
    assert project_failure(record).workflow_id == "12"
    record.status = "success"
    assert project_failure(record) is None
    record.status = "failed"
    ext["publish"]["online"] = 13
    assert project_failure(record).workflow_id != "12"


def test_historical_failure_never_echoes_legacy_error_message():
    record = SimpleNamespace(status="failed", ext={"source_status": "building", "error_message": "Authorization: private"}, gmt_modified=datetime(2026, 12, 8))
    failure = project_failure(record)
    assert failure.code == "BUILD_FAILED"
    assert "private" not in failure.model_dump_json()


def test_previous_stage_snapshot_cannot_be_shown_as_online_failure():
    failure = from_exception(RuntimeError(), "building", {})
    row = SimpleNamespace(status="failed", ext={"source_status": "online_pub", "failure": failure.model_dump(mode="json")}, gmt_modified=datetime(2026, 12, 8))
    assert project_failure(row).code == "DEPLOYMENT_FAILED"
    assert project_failure(row).stage == "online"


def test_snapshot_with_missing_current_workflow_is_not_current():
    failure = from_progress({}, "online_pub", {}, 12)
    row = SimpleNamespace(status="failed", ext={"source_status": "online_pub", "failure": failure.model_dump(mode="json")}, gmt_modified=datetime(2026, 12, 8))
    assert project_failure(row).workflow_id is None


def test_current_engine_backup_failure_preserves_serving_status():
    row = SimpleNamespace(status="success", ext={"restart": {"engine": "aicoding", "status": "FAILED", "phase": "BACKING_UP", "operation_id": "a" * 32, "message": "private token", "online": 12}}, gmt_modified=datetime(2026, 12, 8))
    failure = project_failure(row)
    assert failure.code == "BACKUP_FAILED"
    assert failure.action == "restart_publish"
    assert failure.operation_id == "a" * 32
    assert failure.workflow_id is None
    assert "private" not in failure.model_dump_json()
    row.ext["restart"]["status"] = "RUNNING"
    assert project_failure(row) is None


def test_all_artifact_error_codes_have_safe_failure_summaries():
    from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
        ServiceArtifactBuildError, ServiceArtifactBuildErrorCode,
    )

    for code in ServiceArtifactBuildErrorCode:
        failure = from_exception(ServiceArtifactBuildError(code, "credential=private"), "building", {})
        assert failure.code == code.value
        assert "private" not in failure.model_dump_json()


def test_unrecognized_typed_artifact_error_uses_contextual_fallback():
    from agentclaw.community.core.service_bot.services.deploy.artifact_build_request import (
        ServiceArtifactBuildError, ServiceArtifactBuildErrorCode,
    )

    error = ServiceArtifactBuildError(ServiceArtifactBuildErrorCode.SNAPSHOT_INVALID, "credential=private")
    error.code = SimpleNamespace(value="SERVICE_ARTIFACT_UNRECOGNIZED")
    failure = from_exception(error, "building", {})
    assert failure.code == "BUILD_FAILED"
    assert "private" not in failure.model_dump_json()
