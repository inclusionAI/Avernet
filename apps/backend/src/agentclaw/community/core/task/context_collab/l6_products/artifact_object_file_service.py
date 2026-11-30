"""Internal stage object-file storage without login, Relay or legacy graphs.

The shared Task artifact repository stores these rows under ``000000_todo_task``;
``node_id`` contains the stage rollout ID and ``attempt`` stays NULL. These
files do not themselves report an Event, accept a Stage or advance execution.
"""

from __future__ import annotations

import logging
import time
from abc import abstractmethod
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from agentclaw.community.core.repository.protocols.task import (
    TaskArtifactRepositoryProtocol,
)
from agentclaw.community.core.task.domain.errors import (
    TaskArtifactContentError,
    TaskArtifactObjectNotFoundError,
    TaskArtifactStorageError,
    TaskArtifactStorageNotConfiguredError,
    TaskArtifactUploadTooLargeError,
)
from agentclaw.community.core.task.repository.types import TaskArtifactRecord
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage import (
    TaskArtifactObjectReadStatus,
    TaskArtifactObjectStoragePlugin,
)
from agentclaw.community.core.task.task_context.task_artifact.artifact_object_storage_config import (
    TaskArtifactStorageConfig,
)
from agentclaw.community.core.task.task_context.task_artifact.models import (
    ArtifactKind,
    FileContent,
    StorageType,
    artifact_content_hash,
    new_artifact_id,
)

logger = logging.getLogger("task.context_collab.artifact")

ARTIFACT_TASK_ID = "000000_todo_task"
_DEFAULT_FILE_TYPE = "application/octet-stream"
_DEFAULT_FILE_NAME = "artifact.bin"
_EXT_FILE_TYPES = {
    ".md": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".json": "application/json",
    ".csv": "text/csv",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".zip": "application/zip",
}


@dataclass(frozen=True)
class ContextCollabArtifactObjectDownload:
    record: TaskArtifactRecord
    payload: bytes


@runtime_checkable
class ContextCollabArtifactObjectFileServiceProtocol(Protocol):
    """Trusted-ingress file operations, not an authentication or Stage API.

    Upload scopes a file by a positive stage rollout ID, without looking up a
    legacy Task graph, checking a retry counter or claiming a caller identity.
    Download serves only this service's ``000000_todo_task`` namespace, not protected
    artifacts from the original Task upload API. Both use the deployment's
    shared object-store configuration and preserve its size/failure semantics.
    """

    @abstractmethod
    def upload_object_file(
        self,
        *,
        stage_rollout_id: int,
        file_name: str,
        payload: bytes,
        artifact_name: str | None = None,
        is_final_artifact: str = "false",
        content_type: str | None = None,
    ) -> TaskArtifactRecord:
        """Store bytes before appending an artifact row; write failures propagate."""
        ...

    @abstractmethod
    def read_object_file(self, artifact_id: str) -> ContextCollabArtifactObjectDownload:
        """Read only stage-scoped OBJECT_FILE rows after namespace/key validation."""
        ...


class ContextCollabArtifactObjectFileService(
    ContextCollabArtifactObjectFileServiceProtocol
):
    def __init__(
        self,
        artifact_repo: TaskArtifactRepositoryProtocol,
        object_storage: TaskArtifactObjectStoragePlugin | None,
        config: TaskArtifactStorageConfig,
    ) -> None:
        self._artifact_repo = artifact_repo
        self._object_storage = object_storage
        self._config = config

    def upload_object_file(
        self,
        *,
        stage_rollout_id: int,
        file_name: str,
        payload: bytes,
        artifact_name: str | None = None,
        is_final_artifact: str = "false",
        content_type: str | None = None,
    ) -> TaskArtifactRecord:
        storage = self._storage()
        if type(stage_rollout_id) is not int or stage_rollout_id <= 0:
            raise TaskArtifactContentError(
                "stage_rollout_id must be a positive integer"
            )
        if not isinstance(payload, (bytes, bytearray)):
            raise TaskArtifactContentError("upload payload must be bytes")
        payload = bytes(payload)
        if len(payload) > self._config.max_upload_mb * 1024 * 1024:
            raise TaskArtifactUploadTooLargeError(
                "upload exceeds configured size limit"
            )
        if artifact_name is not None and (
            not isinstance(artifact_name, str) or len(artifact_name) > 255
        ):
            raise TaskArtifactContentError(
                "artifact_name must be at most 255 characters"
            )
        if not isinstance(file_name, str) or not file_name:
            raise TaskArtifactContentError("file_name must be a nonempty string")
        display_name = artifact_name or file_name
        if len(display_name) > 255:
            raise TaskArtifactContentError(
                "artifact_name must be at most 255 characters"
            )
        basename = file_name.replace("\\", "/").rsplit("/", 1)[-1]
        basename = "".join(char for char in basename if ord(char) >= 0x20).strip()
        basename = basename or _DEFAULT_FILE_NAME
        key = (
            f"{self._config.key_prefix}/{ARTIFACT_TASK_ID}/"
            f"{stage_rollout_id}/{basename}"
        )
        _, separator, suffix = basename.rpartition(".")
        extension = f".{suffix.lower()}" if separator else ""
        file_type = (content_type or "").strip() or _EXT_FILE_TYPES.get(
            extension, _DEFAULT_FILE_TYPE
        )
        content = FileContent(
            storage_type=StorageType.OBJECT_FILE,
            storage_id=key,
            file_type=file_type,
            file_name=file_name,
            file_id=None,
            is_final_artifact=is_final_artifact,
        )
        record = TaskArtifactRecord(
            artifact_id=new_artifact_id(),
            artifact_name=display_name,
            task_id=ARTIFACT_TASK_ID,
            node_id=str(stage_rollout_id),
            attempt=None,
            scope_session_id=None,
            kind=ArtifactKind.FILE.value,
            storage=StorageType.OBJECT_FILE.value,
            content=content,
            content_hash=artifact_content_hash(content),
            creator="system",
            modifier=None,
            created_at=int(time.time() * 1000),
        )
        if not storage.put_object(key, payload):
            raise TaskArtifactStorageError(
                "object storage write failed; artifact not saved"
            )
        try:
            return self._artifact_repo.append(record)
        except Exception:
            logger.exception(
                "[context-collab-artifact] row write failed after object put "
                "stage_rollout_id=%s key=%s",
                stage_rollout_id,
                key,
            )
            raise

    def read_object_file(self, artifact_id: str) -> ContextCollabArtifactObjectDownload:
        storage = self._storage()
        record = self._artifact_repo.get_by_artifact_id(artifact_id)
        if record is None or record.task_id != ARTIFACT_TASK_ID:
            raise TaskArtifactObjectNotFoundError(artifact_id)
        content = record.content
        if (
            record.kind != ArtifactKind.FILE.value
            or not isinstance(content, FileContent)
            or content.storage_type is not StorageType.OBJECT_FILE
        ):
            raise TaskArtifactContentError("artifact is not an OBJECT_FILE")
        node_id = record.node_id or ""
        if not node_id.isascii() or not node_id.isdigit() or int(node_id) <= 0:
            raise TaskArtifactContentError("artifact has no valid stage rollout ID")
        if node_id != str(int(node_id)) or record.attempt is not None:
            raise TaskArtifactContentError("artifact does not have a stage-only scope")
        prefix = f"{self._config.key_prefix}/{ARTIFACT_TASK_ID}/{node_id}/"
        if not content.storage_id.startswith(prefix):
            raise TaskArtifactContentError(
                "artifact key is outside its stage namespace"
            )
        read = storage.get_object(content.storage_id)
        if read.status is TaskArtifactObjectReadStatus.NOT_FOUND:
            raise TaskArtifactObjectNotFoundError(artifact_id)
        if (
            read.status is not TaskArtifactObjectReadStatus.FOUND
            or read.content is None
        ):
            raise TaskArtifactStorageError("object storage read failed")
        return ContextCollabArtifactObjectDownload(record, read.content)

    def _storage(self) -> TaskArtifactObjectStoragePlugin:
        if self._object_storage is None:
            raise TaskArtifactStorageNotConfiguredError(
                "task_artifact object storage is not configured"
            )
        return self._object_storage
