"""Stage file storage has no legacy graph, attempt, login or Relay dependency."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest

from agentclaw.community.core.repository.protocols.task import (
    TaskArtifactRepositoryProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileService,
)
from agentclaw.community.core.task.domain.errors import (
    TaskArtifactContentError,
    TaskArtifactObjectNotFoundError,
    TaskArtifactStorageError,
    TaskArtifactStorageNotConfiguredError,
    TaskArtifactUploadTooLargeError,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage import (
    TaskArtifactObjectReadResult,
    TaskArtifactObjectReadStatus,
    TaskArtifactObjectStoragePlugin,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage_config import (
    TaskArtifactStorageConfig,
)
from agentclaw.community.core.task.task_context.task_artifact.models import TextContent

PAYLOAD = b"stage-file-bytes"


@pytest.fixture
def runtime():
    records = {}
    objects = {}
    repository = create_autospec(TaskArtifactRepositoryProtocol, instance=True)
    storage = create_autospec(TaskArtifactObjectStoragePlugin, instance=True)

    def append(record):
        records[record.artifact_id] = record
        return record

    def put(key, content):
        objects[key] = content
        return True

    def get(key):
        if key not in objects:
            return TaskArtifactObjectReadResult(TaskArtifactObjectReadStatus.NOT_FOUND)
        return TaskArtifactObjectReadResult(
            TaskArtifactObjectReadStatus.FOUND, objects[key]
        )

    repository.append.side_effect = append
    repository.get_by_artifact_id.side_effect = records.get
    storage.put_object.side_effect = put
    storage.get_object.side_effect = get
    service = ContextCollabArtifactObjectFileService(
        artifact_repo=repository,
        object_storage=storage,
        config=TaskArtifactStorageConfig(max_upload_mb=1),
    )
    return SimpleNamespace(
        service=service,
        repository=repository,
        storage=storage,
        records=records,
        objects=objects,
    )


def _upload(runtime, **kwargs):
    return runtime.service.upload_object_file(
        **{
            "stage_rollout_id": 15,
            "file_name": "report.pdf",
            "payload": PAYLOAD,
            **kwargs,
        }
    )


def test_upload_download_without_task_graph_or_credentials(runtime):
    record = _upload(runtime, is_final_artifact="true")
    assert record.task_id == "000000_todo_task"
    assert record.node_id == "15"
    assert record.attempt is None
    assert record.creator == "system"
    assert record.scope_session_id is None
    assert record.content.storage_id == "task-artifacts/000000_todo_task/15/report.pdf"
    assert record.content.file_type == "application/pdf"
    assert record.content.is_final_artifact == "true"
    assert record.content_hash
    assert record.created_at > 0
    runtime.storage.put_object.assert_called_once_with(
        record.content.storage_id, PAYLOAD
    )
    runtime.repository.append.assert_called_once_with(record)
    download = runtime.service.read_object_file(record.artifact_id)
    assert download.record == record
    assert download.payload == PAYLOAD


def test_uploads_are_scoped_to_distinct_stage_ids(runtime):
    first = _upload(runtime)
    second = _upload(runtime, stage_rollout_id=16, payload=b"another stage")
    assert first.content.storage_id != second.content.storage_id
    assert runtime.service.read_object_file(first.artifact_id).payload == PAYLOAD
    assert (
        runtime.service.read_object_file(second.artifact_id).payload == b"another stage"
    )


def test_reupload_retains_named_key_and_appends_without_fabricating_attempt(runtime):
    first = _upload(runtime)
    second = _upload(runtime, payload=b"updated bytes")
    assert first.artifact_id != second.artifact_id
    assert first.content.storage_id == second.content.storage_id
    assert first.attempt is second.attempt is None
    assert (
        runtime.service.read_object_file(second.artifact_id).payload == b"updated bytes"
    )


@pytest.mark.parametrize("stage_id", [0, -1, True, "15", None, 1.5])
def test_invalid_stage_id_is_rejected_before_storage(runtime, stage_id):
    with pytest.raises(TaskArtifactContentError):
        _upload(runtime, stage_rollout_id=stage_id)
    runtime.storage.put_object.assert_not_called()
    runtime.repository.append.assert_not_called()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"payload": "not bytes"},
        {"file_name": ""},
        {"file_name": ".."},
        {"file_name": "x" * 256},
        {"artifact_name": "x" * 256},
        {"is_final_artifact": "TRUE"},
    ],
)
def test_invalid_content_is_rejected_before_storage(runtime, kwargs):
    with pytest.raises(TaskArtifactContentError):
        _upload(runtime, **kwargs)
    runtime.storage.put_object.assert_not_called()
    runtime.repository.append.assert_not_called()


def test_oversize_upload_is_rejected_before_storage(runtime):
    with pytest.raises(TaskArtifactUploadTooLargeError):
        _upload(runtime, payload=b"x" * (1024 * 1024 + 1))
    runtime.storage.put_object.assert_not_called()
    runtime.repository.append.assert_not_called()


def test_filename_cannot_move_object_out_of_stage_prefix(runtime):
    record = _upload(runtime, file_name="../folder\\report.pdf")
    assert record.content.storage_id == "task-artifacts/000000_todo_task/15/report.pdf"


def test_explicit_mime_type_and_artifact_name_are_preserved(runtime):
    record = _upload(
        runtime,
        artifact_name="reviewed report",
        content_type=" custom/type ",
    )
    assert record.artifact_name == "reviewed report"
    assert record.content.file_type == "custom/type"


def test_extensionless_filename_uses_binary_mime_default(runtime):
    record = _upload(runtime, file_name="pdf")
    assert record.content.file_type == "application/octet-stream"


def test_failed_object_put_does_not_append_record(runtime):
    runtime.storage.put_object.side_effect = lambda key, content: False
    with pytest.raises(TaskArtifactStorageError):
        _upload(runtime)
    runtime.repository.append.assert_not_called()


def test_database_failure_is_propagated_after_object_put(runtime):
    runtime.repository.append.side_effect = RuntimeError("database write failed")
    with pytest.raises(RuntimeError, match="database write failed"):
        _upload(runtime)
    assert runtime.objects["task-artifacts/000000_todo_task/15/report.pdf"] == PAYLOAD
    assert not runtime.records


@pytest.mark.parametrize("method", ["upload", "download"])
def test_unconfigured_storage_returns_explicit_error(runtime, method):
    service = ContextCollabArtifactObjectFileService(
        runtime.repository, None, TaskArtifactStorageConfig()
    )
    with pytest.raises(TaskArtifactStorageNotConfiguredError):
        if method == "upload":
            service.upload_object_file(
                stage_rollout_id=15, file_name="report.pdf", payload=PAYLOAD
            )
        else:
            service.read_object_file("unknown")


def test_unknown_artifact_does_not_read_object_storage(runtime):
    with pytest.raises(TaskArtifactObjectNotFoundError):
        runtime.service.read_object_file("unknown")
    runtime.storage.get_object.assert_not_called()


@pytest.mark.parametrize("task_id", ["protected-task", "todo_task"])
def test_new_download_does_not_expose_other_task_artifacts(runtime, task_id):
    record = _upload(runtime)
    runtime.records[record.artifact_id] = replace(record, task_id=task_id)
    with pytest.raises(TaskArtifactObjectNotFoundError):
        runtime.service.read_object_file(record.artifact_id)
    runtime.storage.get_object.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"node_id": None},
        {"node_id": "../15"},
        {"node_id": "0"},
        {"node_id": "015"},
        {"node_id": "١٥"},
        {"attempt": 0},
        {"kind": "text", "content": TextContent(text="not a file")},
    ],
)
def test_corrupt_or_non_stage_scope_cannot_be_downloaded(runtime, changes):
    record = _upload(runtime)
    runtime.records[record.artifact_id] = replace(record, **changes)
    with pytest.raises(TaskArtifactContentError):
        runtime.service.read_object_file(record.artifact_id)
    runtime.storage.get_object.assert_not_called()


@pytest.mark.parametrize(
    "key",
    [
        "task-artifacts/000000_todo_task/16/report.pdf",
        "other/000000_todo_task/15/report.pdf",
        "task-artifacts/todo_task/15/report.pdf",
    ],
)
def test_object_key_must_match_deployment_and_exact_stage(runtime, key):
    record = _upload(runtime)
    runtime.records[record.artifact_id] = replace(
        record, content=replace(record.content, storage_id=key)
    )
    with pytest.raises(TaskArtifactContentError):
        runtime.service.read_object_file(record.artifact_id)
    runtime.storage.get_object.assert_not_called()


def test_missing_object_returns_not_found(runtime, caplog):
    import logging

    record = _upload(runtime)
    runtime.objects.clear()
    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(TaskArtifactObjectNotFoundError):
            runtime.service.read_object_file(record.artifact_id)
    records = [entry for entry in caplog.records if entry.name == "start"]
    assert records and all(entry.levelno <= logging.INFO for entry in records)
    last = records[-1].getMessage()
    assert last.startswith("CONTEXT_COLLAB， ") and "state=expected" in last
    assert not any(
        entry.getMessage().startswith("CONTEXT_COLLAB_ERROR") for entry in records
    )


@pytest.mark.parametrize(
    "read",
    [
        TaskArtifactObjectReadResult(TaskArtifactObjectReadStatus.FAILED),
        TaskArtifactObjectReadResult(TaskArtifactObjectReadStatus.FOUND, None),
    ],
)
def test_storage_read_failures_are_not_empty_success(runtime, read):
    record = _upload(runtime)
    runtime.storage.get_object.side_effect = None
    runtime.storage.get_object.return_value = read
    with pytest.raises(TaskArtifactStorageError):
        runtime.service.read_object_file(record.artifact_id)


def test_unknown_artifact_is_an_expected_outcome_not_an_error(runtime, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="start"):
        with pytest.raises(TaskArtifactObjectNotFoundError):
            runtime.service.read_object_file("unknown")
    records = [entry for entry in caplog.records if entry.name == "start"]
    assert records
    assert all(entry.levelno <= logging.INFO for entry in records)
    last = records[-1].getMessage()
    assert last.startswith("CONTEXT_COLLAB， ")
    assert "state=expected" in last
    assert "error_type=TaskArtifactObjectNotFoundError" in last
    assert "state=failed" not in last
    assert not any(entry.getMessage().startswith("CONTEXT_COLLAB_ERROR") for entry in records)
