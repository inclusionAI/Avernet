"""Receive-time multipart bounds for ``POST /openapi/v1/bots/{bot_id}/skills/upload-folder``."""

from __future__ import annotations

import importlib
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi_injector import attach_injector
from injector import Injector, Module

from agentclaw.community.adapters.http.openapi_v1.admission import ActingCaller
from agentclaw.community.adapters.http.openapi_v1.dependencies import (
    require_principal,
)
from agentclaw.community.adapters.http.openapi_v1.principal import (
    require_acting_caller,
    require_granted_addressed_bot,
)
from agentclaw.community.adapters.http.openapi_v1.skills.router import router
from agentclaw.community.api.local_skill_upload_service import (
    LocalSkillUploadServiceProtocol,
)
from agentclaw.community.core.gateway_principal import (
    GatewayUser,
    UserPrincipal,
    VerifiedCaller,
)


@pytest.fixture
def upload_service() -> MagicMock:
    service = MagicMock(spec=LocalSkillUploadServiceProtocol)
    service.upload_local_skill_files = AsyncMock()
    service.upload_local_skill = AsyncMock()
    return service


@pytest.fixture
def client(upload_service: MagicMock) -> TestClient:
    app = FastAPI()

    class _Module(Module):
        def configure(self, binder) -> None:
            binder.bind(LocalSkillUploadServiceProtocol, to=upload_service)

    attach_injector(app, Injector([_Module()]))
    app.dependency_overrides[require_principal] = lambda: VerifiedCaller(
        principals=(
            UserPrincipal(subject=GatewayUser(id="owner-1", username="owner-1")),
        )
    )
    app.dependency_overrides[require_acting_caller] = lambda: ActingCaller(
        user_id="owner-1", app_id=None
    )
    app.dependency_overrides[require_granted_addressed_bot] = lambda: "owner-1"
    app.include_router(router)
    return TestClient(app)


def test_upload_folder_rejects_over_1000_files_as_413_too_many_files(
    client: TestClient, upload_service: MagicMock
) -> None:
    """Reproduces the Starlette default max_files=1000 trap -> must return 413101."""
    count = 1001
    files = [("files", (f"f{i}.txt", b"x", "text/plain")) for i in range(count)]
    paths = [f"demo/f{i}.txt" for i in range(count)]

    response = client.post(
        "/openapi/v1/bots/bot-1/skills/upload-folder?owner_id=owner-1&user_id=owner-1",
        files=files,
        data={"file_paths": json.dumps(paths)},
    )

    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413101
    assert body["data"] == {"reason": "too_many_files"}
    upload_service.upload_local_skill_files.assert_not_called()


def test_upload_folder_caps_single_file_before_spooling_to_disk(
    client: TestClient, upload_service: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import starlette.formparsers

    multipart_limits_module = importlib.import_module(
        "agentclaw.community.adapters.http.openapi_v1.spaces.multipart_limits"
    )
    real_spooled_file = starlette.formparsers.SpooledTemporaryFile
    file_limit = 8

    class _DiskCap:
        def __init__(self, *args, **kwargs):
            self._file = real_spooled_file(*args, **kwargs)

        def write(self, content):
            if self._file.tell() + len(content) > file_limit:
                raise AssertionError("multipart parser wrote past the file limit")
            return self._file.write(content)

        def __getattr__(self, name):
            return getattr(self._file, name)

    monkeypatch.setattr(multipart_limits_module, "MAX_FILE_BYTES", file_limit)
    monkeypatch.setattr(starlette.formparsers, "SpooledTemporaryFile", _DiskCap)

    response = client.post(
        "/openapi/v1/bots/bot-1/skills/upload-folder?owner_id=owner-1&user_id=owner-1",
        files=[
            ("files", ("SKILL.md", b"x" * (file_limit + 1), "application/octet-stream"))
        ],
        data={"file_paths": '["SKILL.md"]'},
    )

    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413101
    assert body["data"] == {"reason": "file_too_large"}
    upload_service.upload_local_skill_files.assert_not_called()


def test_upload_folder_caps_aggregate_bytes(
    client: TestClient, upload_service: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    multipart_limits_module = importlib.import_module(
        "agentclaw.community.adapters.http.openapi_v1.spaces.multipart_limits"
    )
    monkeypatch.setattr(multipart_limits_module, "MAX_FILE_BYTES", 8)
    monkeypatch.setattr(multipart_limits_module, "MAX_EXPANDED_BYTES", 8)

    response = client.post(
        "/openapi/v1/bots/bot-1/skills/upload-folder?owner_id=owner-1&user_id=owner-1",
        files=[
            ("files", ("SKILL.md", b"12345", "text/markdown")),
            ("files", ("README.md", b"67890", "text/markdown")),
        ],
        data={"file_paths": '["SKILL.md","README.md"]'},
    )

    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413101
    assert body["data"] == {"reason": "expanded_too_large"}
    upload_service.upload_local_skill_files.assert_not_called()


def test_upload_folder_rejects_oversized_file_paths_field_as_too_many_files(
    client: TestClient, upload_service: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    multipart_limits_module = importlib.import_module(
        "agentclaw.community.adapters.http.openapi_v1.spaces.multipart_limits"
    )
    monkeypatch.setattr(multipart_limits_module, "MAX_FILES", 1)
    monkeypatch.setattr(multipart_limits_module, "MAX_PATH_LENGTH", 4)

    response = client.post(
        "/openapi/v1/bots/bot-1/skills/upload-folder?owner_id=owner-1&user_id=owner-1",
        files=[("files", ("SKILL.md", b"ok", "text/markdown"))],
        data={"file_paths": json.dumps(["a" * 100])},
    )

    assert response.status_code == 413
    body = response.json()
    assert body["code"] == 413101
    assert body["data"] == {"reason": "too_large"}
    upload_service.upload_local_skill_files.assert_not_called()


def test_raw_zip_route_leaves_multipart_body_to_handler(
    client: TestClient, upload_service: MagicMock
) -> None:
    """``POST /skills`` must still return 400101 invalid_package for multipart input."""
    response = client.post(
        "/openapi/v1/bots/bot-1/skills?owner_id=owner-1&user_id=owner-1",
        headers={"content-type": "multipart/form-data; boundary=x"},
        content=b"--x--",
    )

    assert response.status_code == 400
    body = response.json()
    assert body["code"] == 400101
    upload_service.upload_local_skill.assert_not_called()
