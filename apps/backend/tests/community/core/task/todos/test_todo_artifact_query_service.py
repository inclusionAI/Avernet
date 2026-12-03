from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agentclaw.community.core.task.repository.types import TaskArtifactRecord
from agentclaw.community.core.task.context_collab.l6_products.artifact_object_file_service import (
    ContextCollabArtifactObjectDownload,
)
from agentclaw.community.core.task.task_context.task_artifact.models import (
    FileContent,
    StorageType,
)

from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l5_methods.collet_rollout import (
    ColletRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    RolloutList,
)
from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactKind,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.errors import TodoArtifactObjectNotFoundError
from agentclaw.community.core.task.todos.services.todo_artifact_query_service import (
    TodoArtifactQueryService,
)

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


def _todo(product_collet_id: int | None = None) -> TodoRecord:
    return TodoRecord(
        todo_id="todo_1",
        space_id=7,
        title="Build product docs",
        description="Produce the product documentation",
        bot_id="bot_1",
        bot_name="Bot One",
        status=TodoStatus.IN_PROGRESS,
        collab_context_id=None,
        created_by="user_1",
        created_at=NOW,
        updated_at=NOW,
        product_collet_id=product_collet_id,
    )


class _TodoService:
    def __init__(self, todo: TodoRecord) -> None:
        self.todo = todo

    def get_todo(self, **kwargs) -> TodoRecord:
        assert kwargs == {
            "todo_id": "todo_1",
            "actor_id": "user_1",
            "env": None,
        }
        return self.todo

    def list_stages(self, **kwargs) -> tuple[()]:
        assert kwargs == {
            "todo_id": "todo_1",
            "actor_id": "user_1",
            "env": None,
        }
        return ()


class _ArtifactService:
    def __init__(self) -> None:
        self.calls = 0

    def list_artifacts(self, **kwargs) -> tuple[TodoArtifactRecord, ...]:
        self.calls += 1
        assert kwargs == {"todo_id": "todo_1", "actor_id": "user_1", "env": None}
        return (
            TodoArtifactRecord(
                artifact_id="todoartifact_legacy",
                todo_id="todo_1",
                collab_context_id="context_1",
                execution_id="todoexec_1",
                artifact_name="Result",
                artifact_kind=TodoArtifactKind.TEXT,
                content={"text": "done"},
                content_hash="hash",
                creator="bot_1",
                created_at=NOW,
                updated_at=NOW,
            ),
        )


class _ContextArtifacts:
    def __init__(self, artifact_id: str = "task-art-stage-file") -> None:
        self.artifact_id = artifact_id
        self.calls = 0
        self.record = TaskArtifactRecord(
            artifact_id=artifact_id,
            artifact_name="analysis report",
            task_id="000000_todo_task",
            node_id="1001",
            attempt=None,
            scope_session_id=None,
            kind="file",
            storage="object_file",
            content=FileContent(
                storage_type=StorageType.OBJECT_FILE,
                storage_id="task-artifacts/000000_todo_task/1001/analysis.txt",
                file_type="text/plain",
                file_name="analysis.txt",
                file_id=None,
                is_final_artifact="true",
            ),
            content_hash="context-artifact-hash",
            creator="bot_1",
            modifier=None,
            created_at=1730000000000,
        )

    def read_object_file(self, artifact_id: str):
        self.calls += 1
        assert artifact_id == self.artifact_id
        return ContextCollabArtifactObjectDownload(self.record, b"file bytes")


class _ProductProfiles:
    def __init__(self, file_content: str = "") -> None:
        self.calls = 0
        self.file_content = file_content

    async def query_collet_rollout(self, collet_id: int, all_rollout: bool = True):
        self.calls += 1
        assert collet_id == 22
        assert all_rollout is False
        stage = StageRollout(
            name="stage_1",
            stage_rollout_id=1001,
            status=StatusEnum.RUN_FINISHED,
            assignee_type="bot",
            assignee_uuid="bot_1",
            input="Produce documents",
            session_id="session_1",
            artifacts=[
                Artifact("doc", "执行结论", ArtifactContentText("完整文本产物")),
                Artifact(
                    "pr",
                    "代码地址",
                    ArtifactContentLink("https://example.test/repo/pr/1", "交付 PR"),
                ),
                Artifact(
                    "file",
                    "附件",
                    ArtifactContentFile(
                        "object",
                        "bucket/example.txt",
                        "example.txt",
                        "text/plain",
                        self.file_content,
                        "task-art-stage-file",
                    ),
                ),
            ],
            acceptances=[],
            error_msg="",
        )
        latest = ColletRollout(
            collet_id=22,
            rollout_id=501,
            stages=[stage],
            content="todo objective",
            status=StatusEnum.RUN_FINISHED,
        )
        stale = ColletRollout(
            collet_id=22,
            rollout_id=500,
            stages=[
                StageRollout(
                    name="stage_1",
                    stage_rollout_id=1000,
                    status=StatusEnum.RUN_FINISHED,
                    assignee_type="bot",
                    assignee_uuid="bot_1",
                    input="Produce stale documents",
                    session_id="session_0",
                    artifacts=[
                        Artifact("stale", "历史产物", ArtifactContentText("历史文本")),
                    ],
                    acceptances=[],
                    error_msg="",
                )
            ],
            content="todo objective",
            status=StatusEnum.RUN_FINISHED,
        )
        values = [latest] if not all_rollout else [stale, latest]
        return RolloutList(
            values,
            revision=2,
            current_rollout_id=501,
            stopped=False,
        )


@pytest.mark.asyncio
async def test_product_todo_projects_latest_stage_inline_artifacts() -> None:
    artifacts = _ArtifactService()
    products = _ProductProfiles()
    service = TodoArtifactQueryService(
        todos=_TodoService(_todo(product_collet_id=22)),
        artifacts=artifacts,
        product_profiles=products,
        context_artifacts=_ContextArtifacts(),
    )

    records = await service.list_artifacts(todo_id="todo_1", actor_id="user_1")

    assert [record.artifact_id for record in records] == [
        "todoartifact_product_1001_1",
        "todoartifact_product_1001_2",
        "task-art-stage-file",
    ]
    assert records[0].artifact_kind is TodoArtifactKind.TEXT
    assert records[0].artifact_name == "执行结论"
    assert records[0].creator == "bot_1"
    assert records[0].content == {
        "text": "完整文本产物",
        "kind": "text",
        "is_final_artifact": False,
    }
    assert records[1].artifact_kind is TodoArtifactKind.URL_LINK
    assert records[1].content["url"] == "https://example.test/repo/pr/1"
    assert records[1].content["type"] == "pr"
    assert records[2].artifact_kind is TodoArtifactKind.FILE
    assert records[2].artifact_name == "附件"
    assert records[2].content == {
        "file_name": "example.txt",
        "file_type": "text/plain",
        "size": 0,
        "kind": "file",
        "is_final_artifact": False,
    }
    assert products.calls == 1
    assert artifacts.calls == 0


@pytest.mark.asyncio
async def test_product_file_content_version_changes_with_identical_metadata() -> None:
    def service_with(file_content: str) -> TodoArtifactQueryService:
        return TodoArtifactQueryService(
            todos=_TodoService(_todo(product_collet_id=22)),
            artifacts=_ArtifactService(),
            product_profiles=_ProductProfiles(file_content=file_content),
            context_artifacts=_ContextArtifacts(),
        )

    first_records = await service_with("AAAA").list_artifacts(
        todo_id="todo_1", actor_id="user_1"
    )
    second_records = await service_with("BBBB").list_artifacts(
        todo_id="todo_1", actor_id="user_1"
    )
    first_file = next(
        record for record in first_records if record.artifact_kind is TodoArtifactKind.FILE
    )
    second_file = next(
        record for record in second_records if record.artifact_kind is TodoArtifactKind.FILE
    )

    assert first_file.content == second_file.content
    assert first_file.content_hash != second_file.content_hash


@pytest.mark.asyncio
async def test_legacy_todo_delegates_to_persisted_artifacts() -> None:
    artifacts = _ArtifactService()
    products = _ProductProfiles()
    service = TodoArtifactQueryService(
        todos=_TodoService(_todo()),
        artifacts=artifacts,
        product_profiles=products,
        context_artifacts=_ContextArtifacts(),
    )

    records = await service.list_artifacts(todo_id="todo_1", actor_id="user_1")

    assert [record.artifact_id for record in records] == ["todoartifact_legacy"]
    assert artifacts.calls == 1
    assert products.calls == 0


@pytest.mark.asyncio
async def test_product_todo_reads_stage_object_file() -> None:
    artifacts = _ArtifactService()
    products = _ProductProfiles()
    context_artifacts = _ContextArtifacts()
    service = TodoArtifactQueryService(
        todos=_TodoService(_todo(product_collet_id=22)),
        artifacts=artifacts,
        product_profiles=products,
        context_artifacts=context_artifacts,
    )

    download = await service.read_file(
        todo_id="todo_1",
        artifact_id="task-art-stage-file",
        actor_id="user_1",
    )

    assert download.payload == b"file bytes"
    assert download.record.artifact_id == "task-art-stage-file"
    assert download.record.artifact_kind is TodoArtifactKind.FILE
    assert download.record.creator == "bot_1"
    assert download.record.content == {
        "kind": "file",
        "file_name": "analysis.txt",
        "file_type": "text/plain",
        "size": len(b"file bytes"),
        "is_final_artifact": True,
    }
    assert context_artifacts.calls == 1
    assert artifacts.calls == 0


@pytest.mark.asyncio
async def test_product_todo_rejects_artifacts_outside_latest_rollout() -> None:
    context_artifacts = _ContextArtifacts()
    context_artifacts.record = TaskArtifactRecord(
        artifact_id="task-art-stage-file",
        artifact_name="analysis report",
        task_id="000000_todo_task",
        node_id="1000",
        attempt=None,
        scope_session_id=None,
        kind="file",
        storage="object_file",
        content=FileContent(
            storage_type=StorageType.OBJECT_FILE,
            storage_id="task-artifacts/000000_todo_task/1000/analysis.txt",
            file_type="text/plain",
            file_name="analysis.txt",
            file_id=None,
            is_final_artifact="true",
        ),
        content_hash="context-artifact-hash",
        creator="bot_1",
        modifier=None,
        created_at=1730000000000,
    )
    service = TodoArtifactQueryService(
        todos=_TodoService(_todo(product_collet_id=22)),
        artifacts=_ArtifactService(),
        product_profiles=_ProductProfiles(),
        context_artifacts=context_artifacts,
    )

    with pytest.raises(TodoArtifactObjectNotFoundError):
        await service.read_file(
            todo_id="todo_1",
            artifact_id="task-art-stage-file",
            actor_id="user_1",
        )

    assert context_artifacts.calls == 1
