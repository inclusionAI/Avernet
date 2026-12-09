"""Credential-free context-collab files have a fixed, stage-only scope."""

from types import SimpleNamespace
from unittest.mock import create_autospec
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector

from agentclaw.community.adapters.http.auth.dependencies import get_current_user
from agentclaw.community.adapters.http.task.collaboration_registration import (
    mount_collaboration_routers,
)
from agentclaw.community.api.task.context_collab_artifact_object_file_service import (
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectDownload,
)
from agentclaw.community.core.task.domain.errors import (
    TaskArtifactContentError,
    TaskArtifactObjectNotFoundError,
    TaskArtifactStorageError,
    TaskArtifactStorageNotConfiguredError,
    TaskArtifactUploadTooLargeError,
)
from agentclaw.community.core.task.repository.types import TaskArtifactRecord
from agentclaw.community.core.task.task_context.task_artifact.models import (
    FileContent,
    StorageType,
)

BASE = "/api/v1/collaboration/task/context_collab/artifacts"
PAYLOAD = b"%PDF-1.4 context-collab artifact"
FILE_NAME = "验收报告.pdf"
FORM = {
    "stage_rollout_id": "15",
    "artifact_name": "reviewed report",
    "is_final_artifact": "true",
}


@pytest.fixture
def delivery():
    service = create_autospec(
        ContextCollabArtifactObjectFileServiceProtocol, instance=True
    )
    record = TaskArtifactRecord(
        artifact_id="task-art-stage-file",
        artifact_name="reviewed report",
        task_id="000000_todo_task",
        node_id="15",
        attempt=None,
        scope_session_id=None,
        kind="file",
        storage="object_file",
        content=FileContent(
            storage_type=StorageType.OBJECT_FILE,
            storage_id="task-artifacts/000000_todo_task/15/report.pdf",
            file_type="application/pdf",
            file_name=FILE_NAME,
            file_id=None,
            is_final_artifact="true",
        ),
        content_hash=None,
        creator="system",
        modifier=None,
        created_at=1730000000000,
    )
    service.upload_object_file.return_value = record
    service.read_object_file.return_value = ContextCollabArtifactObjectDownload(
        record, PAYLOAD
    )
    injector = Injector(auto_bind=False)
    injector.binder.bind(ContextCollabArtifactObjectFileServiceProtocol, to=service)
    app = FastAPI()
    mount_collaboration_routers(app)

    def login_must_not_be_resolved():
        pytest.fail("object-file routes must not resolve user login")

    app.dependency_overrides[get_current_user] = login_must_not_be_resolved
    attach_injector(app, injector)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, service=service, record=record)


def _upload(delivery, *, headers=None, data=None):
    return delivery.client.post(
        BASE + "/object-file",
        data=FORM if data is None else data,
        files={"file": (FILE_NAME, PAYLOAD, "application/pdf")},
        headers=headers,
    )


@pytest.mark.parametrize("headers", [{}, {"X-Relay-Token": "gen-1"}])
def test_upload_requires_no_login_and_forwards_only_stage_scope(delivery, headers):
    response = _upload(
        delivery,
        headers=headers,
        data={
            **FORM,
            "task_id": "forged-task",
            "node_id": "forged-node",
            "attempt": "99",
            "creator": "forged-user",
            "relay_token": "ignored",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["artifact_id"] == delivery.record.artifact_id
    assert data["task_id"] == "000000_todo_task"
    assert data["stage_rollout_id"] == 15
    assert "node_id" not in data
    assert "attempt" not in data
    assert "relay_token" not in data
    assert data["kind"] == "file"
    assert data["content"]["storage_type"] == "object_file"
    assert data["content"]["is_final_artifact"] == "true"
    delivery.service.upload_object_file.assert_called_once_with(
        stage_rollout_id=15,
        artifact_name="reviewed report",
        is_final_artifact="true",
        file_name=FILE_NAME,
        content_type="application/pdf",
        payload=PAYLOAD,
    )


def test_upload_retains_optional_form_defaults(delivery):
    response = _upload(delivery, data={"stage_rollout_id": "15"})
    assert response.status_code == 200, response.text
    args = delivery.service.upload_object_file.call_args.kwargs
    assert args["artifact_name"] is None
    assert args["is_final_artifact"] == "false"


@pytest.mark.parametrize(
    "data",
    [
        {},
        {**FORM, "stage_rollout_id": "not-an-integer"},
        {**FORM, "stage_rollout_id": "0"},
        {**FORM, "stage_rollout_id": "-1"},
        {**FORM, "stage_rollout_id": "1.5"},
        {**FORM, "artifact_name": "x" * 256},
    ],
)
def test_upload_rejects_invalid_form_before_service(delivery, data):
    assert _upload(delivery, data=data).status_code == 422
    delivery.service.upload_object_file.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TaskArtifactContentError("invalid artifact"), 422),
        (TaskArtifactUploadTooLargeError("too large"), 413),
        (TaskArtifactStorageError("storage unavailable"), 502),
        (TaskArtifactStorageNotConfiguredError("not configured"), 503),
    ],
)
def test_upload_preserves_domain_error_mapping(delivery, error, status):
    delivery.service.upload_object_file.side_effect = error
    response = _upload(delivery)
    assert response.status_code == status, response.text
    assert response.json()["code"] == status * 1000


def test_download_without_login_returns_bytes_and_attachment_headers(delivery):
    response = delivery.client.get(BASE + "/artifact-1/content")
    assert response.status_code == 200, response.text
    assert response.content == PAYLOAD
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-length"] == str(len(PAYLOAD))
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''" + quote(FILE_NAME)
    )
    delivery.service.read_object_file.assert_called_once_with("artifact-1")


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (TaskArtifactObjectNotFoundError("missing artifact"), 404),
        (TaskArtifactContentError("not an object file"), 422),
        (TaskArtifactStorageError("storage unavailable"), 502),
        (TaskArtifactStorageNotConfiguredError("not configured"), 503),
    ],
)
def test_download_preserves_domain_error_mapping(delivery, error, status):
    delivery.service.read_object_file.side_effect = error
    response = delivery.client.get(BASE + "/artifact-1/content")
    assert response.status_code == status, response.text
    assert response.json()["code"] == status * 1000


def test_storage_write_failures_are_not_reported_as_success(delivery):
    delivery.service.upload_object_file.side_effect = RuntimeError("row write failed")
    with pytest.raises(RuntimeError, match="row write failed"):
        _upload(delivery)


def test_openapi_has_only_stage_id_and_no_credentials_or_attempt(delivery):
    schema = delivery.client.app.openapi()
    upload = schema["paths"][BASE + "/object-file"]["post"]
    download = schema["paths"][BASE + "/{artifact_id}/content"]["get"]
    for operation in (upload, download):
        assert all(
            "relay" not in parameter["name"].lower()
            for parameter in operation.get("parameters", [])
        )
    body_ref = upload["requestBody"]["content"]["multipart/form-data"]["schema"]["$ref"]
    body = schema["components"]["schemas"][body_ref.rsplit("/", 1)[-1]]
    assert set(body["required"]) == {"stage_rollout_id", "file"}
    assert body["properties"]["stage_rollout_id"]["exclusiveMinimum"] == 0
    assert set(body["properties"]) == {
        "stage_rollout_id",
        "file",
        "artifact_name",
        "is_final_artifact",
    }
    descriptor = schema["components"]["schemas"]["ContextCollabArtifactDescriptor"]
    assert descriptor["properties"]["task_id"]["const"] == "000000_todo_task"
    assert descriptor["properties"]["task_id"]["default"] == "000000_todo_task"
    assert "attempt" not in descriptor["properties"]
    assert "node_id" not in descriptor["properties"]
