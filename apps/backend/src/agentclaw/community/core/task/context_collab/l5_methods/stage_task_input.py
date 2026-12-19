"""Readable, frozen task handoff for product Stage dispatch."""

from ..l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from ..errors import ContextCollabValidationError
from .rollout_contracts import CompiledStage
from .stage_rollout import StageRollout


def _artifact_lines(artifact: Artifact) -> list[str]:
    lines = [f"产物名称：{artifact.name}"]
    # Historical display labels are not the artifact's concrete content kind.
    content = artifact.content
    if isinstance(content, ArtifactContentText):
        lines.extend(["产物类型：text", "产物内容：", content.text])
    elif isinstance(content, ArtifactContentLink):
        lines.extend(
            ["产物类型：link", f"产物链接：{content.link}", f"链接说明：{content.desc}"]
        )
    elif isinstance(content, ArtifactContentFile):
        if not content.artifact_id:
            raise ContextCollabValidationError(
                f"predecessor file artifact {artifact.name!r} requires content.artifact_id; "
                "upload and report the file before dispatch"
            )
        lines.extend(
            [
                "产物类型：file",
                f"artifact_id：{content.artifact_id}",
                "下载文件：使用 context-collab-report skill 的 "
                f"download-artifact --artifact-id {content.artifact_id}",
                f"文件名：{content.file_name}",
                f"文件类型：{content.file_type}",
                f"存储类型：{content.storage_type}",
                f"存储路径：{content.storage_path}",
                "文件内容：",
                content.file_content,
            ]
        )
    else:
        raise ContextCollabValidationError("unknown artifact content shape")
    return lines


def render_stage_task_input(
    content: str,
    stage: StageRollout,
    spec: CompiledStage,
    predecessors: tuple[StageRollout, ...],
    execution_context: str = "",
) -> str:
    """Render actual declared dependencies and this Stage's frozen conditions."""
    task_description = "\n".join(
        part for part in (spec.stage_instruction, content) if part
    )
    lines = [
        "你的任务描述：",
        task_description,
        f"当前节点：{stage.name}",
        f"stage_rollout_id：{stage.stage_rollout_id}",
        f"need_manual_review={str(spec.need_manual_review).lower()}",
    ]
    if execution_context:
        lines.extend(["执行上下文：", execution_context])
    lines.extend(["", "前序节点产物信息："])
    if not predecessors:
        lines.append("无。")
    for predecessor in predecessors:
        lines.append(f"前序节点：{predecessor.name}")
        if not predecessor.artifacts:
            lines.append("无产物。")
        for artifact in predecessor.artifacts:
            lines.extend(_artifact_lines(artifact))
    lines.extend(["", "你的产物验收标准："])
    lines.extend(
        f"{index}、{condition}" for index, condition in enumerate(spec.conditions, 1)
    )
    lines.extend(
        [
            "",
            "注意：如果前序节点有文件产物，可以使用 context-collab-report skill 下载文件产物。",
            (
                f"请记住本次任务的 stage_rollout_id={stage.stage_rollout_id}，"
                "上报结果时必须将该值填入请求体的 event.stage_rollout_id 字段，"
                "不要使用其他节点或历史执行的 ID。"
            ),
            (
                "重要：need_manual_review=true，需要人工审批。请将此参数传给 "
                "context-collab-report skill（report --need-manual-review true）；"
                "正常执行完成后上报 event.type=RUN_FINISHED、产物和空的 acceptances=[]，"
                "等待人工审批，不要自行上报验收通过或验收失败。"
                if spec.need_manual_review
                else "重要：need_manual_review=false，无需人工审批。请将此参数传给 "
                "context-collab-report skill（report --need-manual-review false）；"
                "正常完成后自行按验收标准检查，上报 event.type=ACCEPTANCE_SUCCEED "
                "或 ACCEPTANCE_FAILED 以及真实验收结果。"
            ),
            "实际执行失败时仍上报 event.type=RUN_FAILED，并说明具体错误。",
            "上报纪律：重试未成功的上报时，原样复用同一 request_id 与同一 payload；"
            "request_id 是定位标识不是计数器，不要为同一 Stage 的同一事实自增序号或换新 ID 重发。",
            "上报返回 HTTP 409 时，读取响应体 JSON 的 data.reason 字段并按下列取值处理，"
            "不要按报错文案或 message 猜测：",
            "data.reason=revision_conflict 表示本次 CAS 提交因并发未成功，"
            "但本 Stage 仍为活跃有效分配：原样复用同一 request_id 与同一 payload 重试，"
            "不要放弃上报。",
            "data.reason=terminal_stage、terminal_controller 或 historical_candidate 表示本 "
            "Stage 或其控制器已确实停止、已历史、已终态或被撤销，本次上报未被接受："
            "不要重试，也不要再为本 Stage 上报新事件，如实记录后结束。",
            "data.reason=allocation_missing 表示本次 RUN_FAILED 没有落在有效运行分配上"
            "（Stage 未处于 RUNNING/RUN_FINISHED）：通知调度侧，不自动重试。",
            "注意：任务完成之后一定要使用 context-collab-report skill 上报产物信息（包含上传文件产物）。",
        ]
    )
    return "\n".join(lines)
