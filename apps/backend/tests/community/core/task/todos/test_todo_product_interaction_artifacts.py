from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from agentclaw.community.core.task.todos.artifact_models import (
    TodoArtifactKind,
    TodoArtifactRecord,
)
from agentclaw.community.core.task.todos.models import TodoRecord, TodoStatus
from agentclaw.community.core.task.todos.services.todo_product_interaction_service import (
    TodoProductInteractionService,
)

NOW = datetime(2026, 12, 8, tzinfo=timezone.utc)


def _todo() -> TodoRecord:
    return TodoRecord(
        todo_id="todo_artifacts",
        space_id=7,
        title="Implement feature",
        description="",
        bot_id="team_1",
        bot_name="Coding team",
        status=TodoStatus.IN_PROGRESS,
        collab_context_id=None,
        created_by="human_1",
        created_at=NOW,
        updated_at=NOW,
        product_collet_id=22,
    )


def _artifact(
    artifact_id: str,
    kind: TodoArtifactKind,
    name: str,
    content: dict[str, Any],
) -> TodoArtifactRecord:
    return TodoArtifactRecord(
        artifact_id=artifact_id,
        todo_id="todo_artifacts",
        collab_context_id="product_collet_22",
        execution_id="product_stage_1001",
        artifact_name=name,
        artifact_kind=kind,
        content={"kind": kind.value, **content},
        content_hash=artifact_id,
        creator="bot_1",
        created_at=NOW,
        updated_at=NOW,
        stage_code="stage_1",
    )


class _Todos:
    def get_todo(self, **_: Any) -> TodoRecord:
        return _todo()

    def get_todo_for_runtime(self, **_: Any) -> TodoRecord:
        return _todo()

    def list_stages(self, **_: Any) -> tuple[object, ...]:
        return ()


class _BotTeams:
    def get_bot_team(self, **_: Any) -> None:
        raise AssertionError("product template must not need a bot team")

    def get_pinned_bot_team_revision(self, **_: Any) -> None:
        raise AssertionError("product template must not need a bot team")


class _Stages:
    def list_stages(self, **_: Any) -> tuple[object, ...]:
        return ()


class _Repository:
    def list_all_interactions(self, *, todo_id: str) -> tuple[object, ...]:
        assert todo_id == "todo_artifacts"
        return ()


class _ProductProfiles:
    async def query_collet_rollout(
        self, collet_id: int, all_rollout: bool = True
    ) -> None:
        raise RuntimeError("runtime unavailable")


class _Projection:
    pass


class _ArtifactQueries:
    async def list_artifacts(
        self,
        *,
        todo_id: str,
        actor_id: str,
        include_history: bool = False,
    ) -> tuple[TodoArtifactRecord, ...]:
        assert todo_id == "todo_artifacts"
        assert actor_id == "human_1"
        assert include_history is True
        return (
            _artifact(
                "text_1", TodoArtifactKind.TEXT, "text artifact", {"text": "done"}
            ),
            _artifact(
                "link_1",
                TodoArtifactKind.URL_LINK,
                "link artifact",
                {"url": "https://example.com"},
            ),
            _artifact(
                "code_1",
                TodoArtifactKind.CODE,
                "code artifact",
                {"pr_link": "https://example.com/pr"},
            ),
            _artifact(
                "file_1",
                TodoArtifactKind.FILE,
                "file artifact",
                {"file_name": "report.md"},
            ),
        )


def test_interaction_page_returns_all_product_artifact_kinds() -> None:
    service = TodoProductInteractionService(
        todos=_Todos(),
        bot_teams=_BotTeams(),
        product_profiles=_ProductProfiles(),
        repository=_Repository(),
        stages=_Stages(),
        projection=_Projection(),
        artifact_queries=_ArtifactQueries(),
    )

    result = asyncio.run(
        service.list_interactions(
            todo_id="todo_artifacts",
            actor_id="human_1",
            page=1,
            page_size=20,
        )
    )

    assert [artifact.artifact_id for artifact in result.artifacts] == [
        "text_1",
        "link_1",
        "code_1",
        "file_1",
    ]
    assert [artifact.artifact_kind for artifact in result.artifacts] == [
        TodoArtifactKind.TEXT,
        TodoArtifactKind.URL_LINK,
        TodoArtifactKind.CODE,
        TodoArtifactKind.FILE,
    ]
    assert result.timeline.error_code == "product_timeline_unavailable"
