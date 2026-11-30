"""Runtime-aware read model for the Todo artifact list endpoint."""

from __future__ import annotations

import asyncio
import hashlib
import json

from injector import inject

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    ProductProfileServiceProtocol,
    RolloutList,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactKind,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.artifact_query_protocol import (
    TodoArtifactQueryServiceProtocol,
)
from agentclaw.community.core.task.todos.artifact_service_protocol import (
    TodoArtifactServiceProtocol,
)
from agentclaw.community.core.task.todos.models import TodoRecord
from agentclaw.community.core.task.todos.service_protocol import TodoServiceProtocol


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
    """Project inline Product artifacts; files await a safe byte-read contract."""
    records: list[TodoArtifactRecord] = []
    for rollout in rollouts:
        for stage in rollout.stages:
            for index, artifact in enumerate(stage.artifacts, start=1):
                if isinstance(artifact.content, ArtifactContentText):
                    kind = TodoArtifactKind.TEXT
                    content = {"text": artifact.content.text}
                elif isinstance(artifact.content, ArtifactContentLink):
                    kind = TodoArtifactKind.URL_LINK
                    content = {
                        "url": artifact.content.link,
                        "type": artifact.type,
                    }
                else:
                    # Product file artifacts need their own safe byte-reading route.
                    continue
                normalized_content = {
                    **content,
                    "kind": kind.value,
                    "is_final_artifact": False,
                }
                records.append(
                    TodoArtifactRecord(
                        artifact_id=(
                            f"todoartifact_product_{stage.stage_rollout_id}_{index}"
                        ),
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
                    )
                )
    return tuple(records)


class TodoArtifactQueryService(TodoArtifactQueryServiceProtocol):
    """Aggregate the artifact read side without exposing protocol internals."""

    @inject
    def __init__(
        self,
        *,
        todos: TodoServiceProtocol,
        artifacts: TodoArtifactServiceProtocol,
        product_profiles: ProductProfileServiceProtocol,
    ) -> None:
        self._todos = todos
        self._artifacts = artifacts
        self._product_profiles = product_profiles

    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        env: str | None = None,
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
                False,
            )
        return _product_artifacts(todo=todo, rollouts=rollouts)
