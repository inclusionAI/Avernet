"""Required upload IDs apply to new in-process progress, not historical decoding."""

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum as E,
    PROGRESS_EVENT_TYPES,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    encode_snapshot,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(PROGRESS_EVENT_TYPES))
@pytest.mark.parametrize("artifact_type", ["file", "document"])
async def test_library_report_rejects_missing_file_id_without_mutating_state(
    created, kind, artifact_type
):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    await h.engine.advance(h.collet.id, h.owner)
    before = h.repository.get_collet(h.collet.id)
    before_bytes = encode_snapshot(before)
    stage = before.current().stages[0]
    artifact = Artifact(
        artifact_type,
        "report",
        ArtifactContentFile(
            "object_file",
            "bucket/report.md",
            "report.md",
            "text/markdown",
            "",
        ),
    )
    event = ProgressEvent(
        kind,
        stage.stage_rollout_id,
        [artifact],
        [
            AcceptanceResult(
                "design is complete", kind is E.ACCEPTANCE_SUCCEED, "checked"
            )
        ]
        if kind in {E.ACCEPTANCE_SUCCEED, E.ACCEPTANCE_FAILED}
        else [],
        "execution failed" if kind is E.RUN_FAILED else "",
    )
    context = ReportContext(h.owner, "file-without-id")
    sends_before = len(h.calls)
    with pytest.raises(Invalid, match="artifact_id"):
        await h.engine.report(event, context)
    assert encode_snapshot(h.repository.get_collet(h.collet.id)) == before_bytes
    assert (
        h.repository.replay(
            context.request_id,
            "progress",
            {
                "event": event.to_dict(),
                "attempt": next(
                    r.attempt
                    for r in before.records
                    if r.stage_id == stage.stage_rollout_id
                ),
            },
            h.owner,
        )
        is None
    )
    assert len(h.calls) == sends_before
    h.evidence.verify.assert_not_awaited()
