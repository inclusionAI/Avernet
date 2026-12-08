from types import SimpleNamespace

from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
)
from agentclaw.community.core.task.todos.services.todo_product_interaction_timeline import (
    _artifact_event,
)


def test_file_artifact_timeline_event_uses_downloadable_artifact_id_without_type_label() -> None:
    event = _artifact_event(
        "todo_1",
        SimpleNamespace(name="stage_1", stage_rollout_id=1001),
        SimpleNamespace(stage_name="需求分析"),
        Artifact(
            "file",
            "需求分析附件",
            ArtifactContentFile(
                "object",
                "bucket/analysis.md",
                "analysis.md",
                "text/markdown",
                "",
                "task-art-stage-file",
            ),
        ),
        2,
        "2026-11-30T06:05:00+00:00",
        501,
    )

    assert event is not None
    assert event.title == "需求分析附件"
    assert event.artifact_id == "task-art-stage-file"
    assert event.description is None
