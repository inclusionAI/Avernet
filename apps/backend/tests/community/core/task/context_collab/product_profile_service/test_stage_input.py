"""Stage handoff is readable text with actual acceptance and predecessor evidence."""

from dataclasses import replace

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    StatusEnum as S,
    EventTypeEnum as E,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    CompiledStage,
    ReportContext,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_rollout import (
    StageRollout,
)
from agentclaw.community.core.task.context_collab.l5_methods.stage_task_input import (
    render_stage_task_input,
)

from agentclaw.community.core.task.context_collab.l5_methods.rollout_lifecycle import (
    apply_progress,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    encode_snapshot,
)

from .helpers import persist_profile


DOWNLOAD_REMINDER = (
    "注意：如果前序节点有文件产物，可以使用 context-collab-report skill 下载文件产物。"
)
REMINDER = (
    "注意：任务完成之后一定要使用 context-collab-report skill "
    "上报产物信息（包含上传文件产物）。"
)


def assert_report_stage_id(message, stage_id):
    assert (
        f"请记住本次任务的 stage_rollout_id={stage_id}，"
        "上报结果时必须将该值填入请求体的 event.stage_rollout_id 字段，"
        "不要使用其他节点或历史执行的 ID。"
    ) in message


def test_predecessors_keep_all_artifact_content_shapes_and_dependency_order():
    stage = StageRollout("实现", 14, S.CREATE, "", "", "", "", [], [], "")
    predecessor = replace(
        stage,
        name="设计",
        stage_rollout_id=13,
        artifacts=[
            Artifact(
                "document", "design.md", ArtifactContentText("# 设计方案\n\n完整内容")
            ),
            Artifact(
                "link",
                "完整设计",
                ArtifactContentLink("https://example.com/design", "说明"),
            ),
            Artifact(
                "file",
                "源码",
                ArtifactContentFile(
                    "object",
                    "obj://bucket/code.py",
                    "code.py",
                    "python",
                    "print('你好')\n",
                    artifact_id="task-art-code",
                ),
            ),
            Artifact(
                "file",
                "报告",
                ArtifactContentFile(
                    "object",
                    "obj://bucket/report.txt",
                    "report.txt",
                    "text",
                    "",
                    artifact_id="task-art-report",
                ),
            ),
        ],
    )
    other = replace(stage, name="讨论", stage_rollout_id=12)
    spec = CompiledStage(
        "实现", (), ("设计", "讨论"), ("代码可运行", "回归测试通过\n包括中文场景")
    )
    result = render_stage_task_input(
        "介绍一下各自的能力", stage, spec, (predecessor, other)
    )

    assert result.startswith(
        "你的任务描述：\n介绍一下各自的能力\n当前节点：实现\nstage_rollout_id：14\n"
    )
    assert result.index("前序节点：设计") < result.index("前序节点：讨论")
    for artifact, kind in zip(
        predecessor.artifacts, ("text", "link", "file", "file"), strict=True
    ):
        assert f"产物名称：{artifact.name}\n产物类型：{kind}" in result
    assert "产物类型：document" not in result
    assert "产物内容：\n# 设计方案\n\n完整内容" in result
    assert "产物链接：https://example.com/design\n链接说明：说明" in result
    assert (
        "文件名：code.py\n文件类型：python\n存储类型：object\n存储路径：obj://bucket/code.py\n文件内容：\nprint('你好')\n"
        in result
    )
    assert (
        "文件名：report.txt\n文件类型：text\n存储类型：object\n存储路径：obj://bucket/report.txt"
        in result
    )
    assert "前序节点：讨论\n无产物。" in result
    assert "你的产物验收标准：\n1、代码可运行\n2、回归测试通过\n包括中文场景" in result
    assert_report_stage_id(result, stage.stage_rollout_id)
    assert result.count(DOWNLOAD_REMINDER) == 1
    assert result.index(DOWNLOAD_REMINDER) < result.index(
        "请记住本次任务的 stage_rollout_id="
    )
    assert result.endswith(REMINDER)
    assert "/api/v1/collaboration/task/context_collab/events" not in result


@pytest.mark.parametrize("reported_type", ["document", "text", "link", "file"])
@pytest.mark.parametrize(
    ("content", "expected_type"),
    [
        (ArtifactContentText("# 成语接龙产物"), "text"),
        (ArtifactContentLink("https://example.com/result", "成语接龙结果"), "link"),
        (
            ArtifactContentFile(
                "object",
                "obj://bucket/result.md",
                "result.md",
                "text/markdown",
                "",
                artifact_id="task-art-result",
            ),
            "file",
        ),
    ],
)
def test_handoff_type_follows_content_shape_without_rewriting_evidence(
    reported_type, content, expected_type
):
    stage = StageRollout("游戏玩家2", 127, S.CREATE, "", "", "", "", [], [], "")
    artifact = Artifact(reported_type, "idiom_result.md", content)
    original = artifact.to_dict()
    predecessor = replace(
        stage, name="游戏玩家1", stage_rollout_id=126, artifacts=[artifact]
    )
    spec = CompiledStage("游戏玩家2", (), ("游戏玩家1",), ("接龙成功",))

    message = render_stage_task_input("五湖四海", stage, spec, (predecessor,))

    assert f"产物名称：idiom_result.md\n产物类型：{expected_type}\n" in message
    assert "产物类型：document" not in message
    if expected_type == "file":
        assert "artifact_id：task-art-result" in message
        assert "download-artifact --artifact-id task-art-result" in message
    else:
        assert "artifact_id：" not in message
    assert artifact.to_dict() == original


@pytest.mark.parametrize("reported_type", ["file", "document"])
@pytest.mark.parametrize(
    ("storage_path", "file_content"),
    [("obj://bucket/result.md", ""), ("", "# 成语接龙产物")],
)
def test_handoff_rejects_predecessor_file_without_upload_id(
    reported_type, storage_path, file_content
):
    stage = StageRollout("游戏玩家2", 127, S.CREATE, "", "", "", "", [], [], "")
    artifact = Artifact(
        reported_type,
        "idiom_result.md",
        ArtifactContentFile(
            "object", storage_path, "idiom_result.md", "text/markdown", file_content
        ),
    )
    predecessor = replace(
        stage, name="游戏玩家1", stage_rollout_id=126, artifacts=[artifact]
    )
    spec = CompiledStage("游戏玩家2", (), ("游戏玩家1",), ("接龙成功",))

    with pytest.raises(Invalid, match="predecessor file.*artifact_id"):
        render_stage_task_input("五湖四海", stage, spec, (predecessor,))
    assert "artifact_id" not in artifact.to_dict()["content"]


@pytest.mark.asyncio
async def test_dispatch_saves_same_text_with_current_stage_conditions(runtime):
    h = runtime
    stages = h.stages.replace(
        "      condition: design is complete",
        "      - condition: 设计文档完整\n      - condition: 覆盖所有需求",
    )
    profile = persist_profile(h, "readable", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "介绍一下各自的能力")
    await h.engine.advance(collet.id, h.owner)
    stage = h.repository.get_collet(collet.id).current().stages[0]
    message = h.calls[0]["message"]

    assert stage.input == message
    assert message.startswith("你的任务描述：\n介绍一下各自的能力\n")
    assert f"当前节点：analysis\nstage_rollout_id：{stage.stage_rollout_id}" in message
    assert_report_stage_id(message, stage.stage_rollout_id)
    assert "前序节点产物信息：\n无。\n" in message
    assert "你的产物验收标准：\n1、设计文档完整\n2、覆盖所有需求" in message
    assert "tests pass" not in message
    assert DOWNLOAD_REMINDER in message
    assert message.endswith(REMINDER)


@pytest.mark.asyncio
async def test_successor_dispatch_has_accepted_predecessor_and_own_conditions(created):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    h.state["value"] = "final"
    await h.engine.advance(h.collet.id, h.owner)
    first = h.repository.get_collet(h.collet.id).current().stages[0]
    await h.engine.report(
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [
                Artifact(
                    "text", "设计.md", ArtifactContentText("# 设计\n接口与实现思路")
                ),
                Artifact(
                    "file",
                    "设计附件",
                    ArtifactContentFile(
                        "object",
                        "obj://bucket/design.zip",
                        "design.zip",
                        "application/zip",
                        "",
                        artifact_id="task-art-0123456789abcdef",
                    ),
                ),
            ],
            [AcceptanceResult("design is complete", True, "checked")],
            "",
        ),
        ReportContext(h.owner, "design-accepted"),
    )
    await h.engine.advance(h.collet.id, h.owner)
    second = h.repository.get_collet(h.collet.id).current().stages[1]
    message = h.calls[-1]["message"]

    assert len(h.calls) == 2
    assert second.input == message
    assert second.stage_rollout_id != first.stage_rollout_id
    assert_report_stage_id(message, second.stage_rollout_id)
    assert (
        f"请记住本次任务的 stage_rollout_id={first.stage_rollout_id}，" not in message
    )
    assert "前序节点产物信息：\n前序节点：analysis\n产物名称：设计.md" in message
    assert "产物名称：设计.md\n产物类型：text" in message
    assert "产物类型：document" not in message
    assert "产物名称：设计附件\n产物类型：file" in message
    assert "产物内容：\n# 设计\n接口与实现思路" in message
    assert "文件名：design.zip" in message
    assert "存储路径：obj://bucket/design.zip" in message
    assert "artifact_id：task-art-0123456789abcdef" in message
    assert "download-artifact --artifact-id task-art-0123456789abcdef" in message
    assert "你的产物验收标准：\n1、tests pass" in message
    assert "design is complete" not in message
    assert DOWNLOAD_REMINDER in message
    assert message.endswith(REMINDER)


@pytest.mark.asyncio
async def test_historical_file_without_id_blocks_new_successor_before_reservation(
    created,
):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]
    # Model a previously accepted historical report, without bypassing the SQL codec.
    apply_progress(
        saved,
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [
                Artifact(
                    "document",
                    "legacy.md",
                    ArtifactContentFile(
                        "object", "obj://bucket/legacy.md", "legacy.md", "text", ""
                    ),
                )
            ],
            [AcceptanceResult("design is complete", True, "checked")],
            "",
        ),
    )
    h.repository.save(saved, saved.revision)
    before = encode_snapshot(h.repository.get_collet(h.collet.id))
    sends_before = len(h.calls)

    with pytest.raises(Invalid, match="predecessor file.*artifact_id"):
        await h.engine.advance(h.collet.id, h.owner)

    assert encode_snapshot(h.repository.get_collet(h.collet.id)) == before
    assert len(h.calls) == sends_before


@pytest.mark.asyncio
async def test_unknown_dispatch_reuses_legacy_frozen_json_input(created):
    h = created
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]
    legacy_input = '{"context": "介绍一下各自的能力", "predecessor_artifacts": {}}'
    saved.current().stages[0] = replace(
        first, assignee_type="bot", assignee_uuid="worker-a", input=legacy_input
    )
    record = next(r for r in saved.records if r.stage_id == first.stage_rollout_id)
    record.attempt = f"stage-execution:{first.stage_rollout_id}"
    record.dispatch_state = "unknown"
    h.repository.save(saved, saved.revision)

    await h.engine.advance(h.collet.id, h.owner, retry_unknown_delivery=True)

    assert h.calls[0]["message"] == legacy_input
    assert "message_id" not in h.calls[0]
    assert h.calls[0]["metadata"]["product_stage_attempt"] == record.attempt
    assert (
        h.repository.get_collet(h.collet.id).current().stages[0].input == legacy_input
    )


@pytest.mark.asyncio
async def test_acceptance_event_time_is_persisted_on_the_stage(created):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]

    apply_progress(
        saved,
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [],
            [],
            "",
            occurred_at="2026-12-04T09:30:00+00:00",
        ),
    )
    h.repository.save(saved, saved.revision)

    reloaded = h.repository.get_collet(h.collet.id)
    assert reloaded.current().stages[0].completed_at == "2026-12-04T09:30:00+00:00"


@pytest.mark.asyncio
async def test_non_completion_event_time_never_becomes_completion_time(created):
    """A non-completion report may carry occurred_at; it must not pin the Todo."""

    h = created
    await h.engine.advance(h.collet.id, h.owner)
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]

    apply_progress(
        saved,
        ProgressEvent(
            E.RUN_FINISHED,
            first.stage_rollout_id,
            [],
            [],
            "",
            occurred_at="2026-12-04T09:00:00+00:00",
        ),
    )
    assert saved.current().stages[0].completed_at is None

    apply_progress(
        saved,
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [],
            [],
            "",
            occurred_at="2026-12-04T09:30:00+00:00",
        ),
    )
    assert saved.current().stages[0].completed_at == "2026-12-04T09:30:00+00:00"


@pytest.mark.asyncio
async def test_review_gated_acceptance_keeps_low_code_event_time(created):
    """Product review must not replace the low-code completion event time."""

    h = created
    await h.engine.advance(h.collet.id, h.owner)
    saved = h.repository.get_collet(h.collet.id)
    first = saved.current().stages[0]

    apply_progress(
        saved,
        ProgressEvent(
            E.ACCEPTANCE_SUCCEED,
            first.stage_rollout_id,
            [],
            [],
            "",
            occurred_at="2026-12-04T09:30:00+00:00",
        ),
        review_required=True,
    )

    stage = saved.current().stages[0]
    assert stage.status is S.REVIEWING
    assert stage.completed_at == "2026-12-04T09:30:00+00:00"
