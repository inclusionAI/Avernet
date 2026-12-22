"""Runtime-aware read model for the Todo artifact list endpoint."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timezone

from injector import inject

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectFileServiceProtocol,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
)
from agentclaw.community.core.repository.protocols.task.todos import (
    TodoRepositoryProtocol,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactDownload,
    TodoArtifactKind,
    TodoArtifactRecord,
    TodoExecutionRecord,
)
from agentclaw.community.core.task.todos.artifact_query_protocol import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.artifact_service_protocol import (
    TodoArtifactServiceProtocol,
)
from agentclaw.community.core.task.todos.errors import (
    TodoArtifactContentError,
    TodoArtifactObjectNotFoundError,
)
from agentclaw.community.core.task.repository.types import TaskArtifactRecord
from agentclaw.community.core.task.task_context.task_artifact.models import FileContent
from agentclaw.community.core.task.todos.models import TodoRecord
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol
from agentclaw.community.core.task.todos.source_models import TodoSourceSnapshot


def _artifact_content_hash(
    *,
    artifact_name: str,
    content: dict[str, object],
) -> str:
    canonical = json.dumps(
        {"artifact_name": artifact_name, "content": content},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _product_artifacts(
    *,
    todo: TodoRecord,
    rollouts: list[ColletRollout],
) -> tuple[TodoArtifactRecord, ...]:
    """Project the latest Product rollout artifacts into public Todo rows."""
    records: list[TodoArtifactRecord] = []
    for rollout in rollouts:
        for stage in rollout.stages:
            for index, artifact in enumerate(stage.artifacts, start=1):
                if isinstance(artifact.content, ArtifactContentText):
                    kind = TodoArtifactKind.TEXT
                    content = {"text": artifact.content.text}
                    artifact_id = (
                        f"todoartifact_product_{stage.stage_rollout_id}_{index}"
                    )
                elif isinstance(artifact.content, ArtifactContentLink):
                    kind = TodoArtifactKind.URL_LINK
                    content = {
                        "url": artifact.content.link,
                        "type": artifact.type,
                    }
                    artifact_id = (
                        f"todoartifact_product_{stage.stage_rollout_id}_{index}"
                    )
                elif isinstance(artifact.content, ArtifactContentFile):
                    kind = TodoArtifactKind.FILE
                    content = {
                        "file_name": artifact.content.file_name,
                        "file_type": artifact.content.file_type,
                        "size": len(artifact.content.file_content.encode("utf-8")),
                        "is_final_artifact": bool(artifact.content.artifact_id),
                    }
                    artifact_id = (
                        artifact.content.artifact_id
                        or f"todoartifact_product_{stage.stage_rollout_id}_{index}"
                    )
                else:
                    continue
                normalized_content = {
                    **content,
                    "kind": kind.value,
                    "is_final_artifact": False,
                }
                records.append(
                    TodoArtifactRecord(
                        artifact_id=artifact_id,
                        todo_id=todo.todo_id,
                        collab_context_id=f"product_collet_{todo.product_collet_id}",
                        execution_id=f"product_stage_{stage.stage_rollout_id}",
                        artifact_name=artifact.name,
                        artifact_kind=kind,
                        content=normalized_content,
                        content_hash=_artifact_content_hash(
                            artifact_name=artifact.name,
                            content=normalized_content,
                        ),
                        creator=stage.assignee_uuid,
                        created_at=todo.updated_at,
                        updated_at=todo.updated_at,
                        stage_code=stage.name,
                    )
                )
    return tuple(records)


def _todo_file_from_context_artifact(
    *,
    todo: TodoRecord,
    artifact_id: str,
    record: TaskArtifactRecord,
    payload: bytes,
) -> TodoArtifactRecord:
    """Map one stage-scoped Protocol file into the public Todo artifact shape."""
    content = record.content
    if not isinstance(content, FileContent):
        raise TodoArtifactContentError("Product artifact is not an OBJECT_FILE")
    file_name = content.file_name
    file_type = content.file_type
    final = content.is_final_artifact == "true"
    creator = record.creator or "system"
    stage_id = int(record.node_id or 0)
    moment = datetime.fromtimestamp(
        record.created_at / 1000,
        tz=timezone.utc,
    )
    return TodoArtifactRecord(
        artifact_id=artifact_id,
        todo_id=todo.todo_id,
        collab_context_id=f"product_collet_{todo.product_collet_id}",
        execution_id=f"product_stage_{stage_id}",
        artifact_name=record.artifact_name or file_name,
        artifact_kind=TodoArtifactKind.FILE,
        content={
            "kind": "file",
            "file_name": file_name,
            "file_type": file_type,
            "size": len(payload),
            "is_final_artifact": final,
        },
        content_hash=record.content_hash or artifact_id,
        creator=creator,
        created_at=moment,
        updated_at=moment,
        stage_code=None,
    )


class TodoArtifactQueryService(TodoArtifactQueryServiceProtocol):
    """Aggregate artifact reads for both legacy and Product runtime Todos without
    exposing the owning runtime's repository or Protocol storage internals."""

    @inject
    def __init__(
        self,
        *,
        todos: TodoServiceProtocol,
        repository: TodoRepositoryProtocol,
        artifacts: TodoArtifactServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
        context_artifacts: ContextCollabArtifactObjectFileServiceProtocol,
    ) -> None:
        self._todos = todos
        self._repository = repository
        self._artifacts = artifacts
        self._product_profiles = product_profiles
        self._context_artifacts = context_artifacts

    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
        include_history: bool = False,
    ) -> tuple[TodoArtifactRecord, ...]:
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        if todo.product_collet_id is None:
            return await asyncio.to_thread(
                self._artifacts.list_artifacts,
                todo_id=todo_id,
                actor_id=actor_id,
                env=env,
            )

        with actor_context_scope(
            ActorContext(
                actor=PrincipalRef("human", actor_id),
                source="todo_artifact_query",
            )
        ):
            rollouts = await self._product_profiles.query_collet_rollout(
                todo.product_collet_id,
                include_history,
            )
        return _product_artifacts(todo=todo, rollouts=rollouts)

    async def list_artifacts_for_execution(
        self,
        *,
        todo_id: str,
        todo_execution_id: str,
        execution_token: str,
        include_history: bool = False,
    ) -> tuple[TodoArtifactRecord, ...]:
        execution, todo = await self._authorize_execution(
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=execution_token,
        )
        if todo.product_collet_id is None:
            return await asyncio.to_thread(
                self._artifacts.list_artifacts_for_execution,
                todo_id=todo_id,
                todo_execution_id=todo_execution_id,
                execution_token=execution_token,
            )

        with actor_context_scope(
            ActorContext(
                actor=PrincipalRef("bot", execution.executor_id),
                source="todo_artifact_execution_query",
            )
        ):
            rollouts = await self._product_profiles.query_collet_rollout(
                todo.product_collet_id,
                include_history,
            )
        return _product_artifacts(todo=todo, rollouts=rollouts)

    async def get_source(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoSourceSnapshot:
        """Return source metadata after checking the actor can read the Todo."""
        await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        source = await asyncio.to_thread(
            self._repository.get_source_binding,
            todo_id=todo_id,
        )
        if source is None:
            return TodoSourceSnapshot(source_type="manual")
        return TodoSourceSnapshot(
            source_type="dima",
            source_import_mode=source.import_mode,
            source_metadata=dict(source.metadata),
            source_url=source.url,
        )

    async def get_source_for_execution(
        self,
        *,
        todo_id: str,
        todo_execution_id: str,
        execution_token: str,
    ) -> TodoSourceSnapshot:
        """Return only source fields after validating the active execution."""
        await self._authorize_execution(
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=execution_token,
        )
        source = await asyncio.to_thread(
            self._repository.get_source_binding,
            todo_id=todo_id,
        )
        if source is None:
            return TodoSourceSnapshot(source_type="manual")
        return TodoSourceSnapshot(
            source_type="dima",
            source_import_mode=source.import_mode,
            source_metadata=dict(source.metadata),
            source_url=source.url,
        )

    async def read_file(
        self,
        *,
        todo_id: str,
        artifact_id: str,
        actor_id: str,
        env: str | None = None,
    ) -> TodoArtifactDownload:
        """Read a file through the runtime that owns the Todo."""
        todo = await asyncio.to_thread(
            self._todos.get_todo,
            todo_id=todo_id,
            actor_id=actor_id,
            env=env,
        )
        if todo.product_collet_id is None:
            return await asyncio.to_thread(
                self._artifacts.read_file,
                todo_id=todo_id,
                artifact_id=artifact_id,
                actor_id=actor_id,
                env=env,
            )
        with actor_context_scope(
            ActorContext(
                actor=PrincipalRef("human", actor_id),
                source="todo_artifact_query",
            )
        ):
            rollouts = await self._product_profiles.query_collet_rollout(
                todo.product_collet_id,
                True,
            )
        allowed_stage_ids = {
            stage.stage_rollout_id for rollout in rollouts for stage in rollout.stages
        }
        download = await asyncio.to_thread(
            self._context_artifacts.read_object_file,
            artifact_id,
        )
        record = download.record
        node_id = getattr(record, "node_id", "") or ""
        if not node_id.isdigit() or int(node_id) not in allowed_stage_ids:
            raise TodoArtifactObjectNotFoundError(artifact_id)
        return TodoArtifactDownload(
            record=_todo_file_from_context_artifact(
                todo=todo,
                artifact_id=artifact_id,
                record=record,
                payload=download.payload,
            ),
            payload=download.payload,
        )

    async def read_file_for_execution(
        self,
        *,
        todo_id: str,
        artifact_id: str,
        todo_execution_id: str,
        execution_token: str,
    ) -> TodoArtifactDownload:
        execution, todo = await self._authorize_execution(
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=execution_token,
        )
        if todo.product_collet_id is None:
            return await asyncio.to_thread(
                self._artifacts.read_file_for_execution,
                todo_id=todo_id,
                artifact_id=artifact_id,
                todo_execution_id=todo_execution_id,
                execution_token=execution_token,
            )
        with actor_context_scope(
            ActorContext(
                actor=PrincipalRef("bot", execution.executor_id),
                source="todo_artifact_execution_query",
            )
        ):
            rollouts = await self._product_profiles.query_collet_rollout(
                todo.product_collet_id,
                True,
            )
        allowed_stage_ids = {
            stage.stage_rollout_id for rollout in rollouts for stage in rollout.stages
        }
        download = await asyncio.to_thread(
            self._context_artifacts.read_object_file,
            artifact_id,
        )
        record = download.record
        node_id = getattr(record, "node_id", "") or ""
        if not node_id.isdigit() or int(node_id) not in allowed_stage_ids:
            raise TodoArtifactObjectNotFoundError(artifact_id)
        return TodoArtifactDownload(
            record=_todo_file_from_context_artifact(
                todo=todo,
                artifact_id=artifact_id,
                record=record,
                payload=download.payload,
            ),
            payload=download.payload,
        )

    async def _authorize_execution(
        self,
        *,
        todo_id: str,
        todo_execution_id: str,
        execution_token: str,
    ) -> tuple[TodoExecutionRecord, TodoRecord]:
        execution = await asyncio.to_thread(
            self._artifacts.authorize_execution,
            todo_id=todo_id,
            todo_execution_id=todo_execution_id,
            execution_token=execution_token,
        )
        todo = await asyncio.to_thread(self._repository.get_todo, todo_id=todo_id)
        return execution, todo
