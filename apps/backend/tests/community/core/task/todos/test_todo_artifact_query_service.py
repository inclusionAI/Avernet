from __future__ import annotations

from datetime import datetime, timezone

import pytest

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


class _ProductProfiles:
    def __init__(self) -> None:
        self.calls = 0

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
                Artifact("pr", "代码地址", ArtifactContentLink("https://example.test/repo/pr/1", "交付 PR")),
                Artifact(
                    "file",
                    "附件",
                    ArtifactContentFile(
                        "object", "bucket/example.txt", "example.txt", "text/plain", ""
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
    )

    records = await service.list_artifacts(todo_id="todo_1", actor_id="user_1")

    assert [record.artifact_id for record in records] == [
        "todoartifact_product_1001_1",
        "todoartifact_product_1001_2",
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
    assert products.calls == 1
    assert artifacts.calls == 0


@pytest.mark.asyncio
async def test_legacy_todo_delegates_to_persisted_artifacts() -> None:
    artifacts = _ArtifactService()
    products = _ProductProfiles()
    service = TodoArtifactQueryService(
        todos=_TodoService(_todo()),
        artifacts=artifacts,
        product_profiles=products,
    )

    records = await service.list_artifacts(todo_id="todo_1", actor_id="user_1")

    assert [record.artifact_id for record in records] == ["todoartifact_legacy"]
    assert artifacts.calls == 1
    assert products.calls == 0
