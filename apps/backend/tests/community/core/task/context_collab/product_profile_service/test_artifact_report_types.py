"""New progress rejects noncanonical or mismatched artifact types before effects."""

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

CONTENTS = {
    "text": ArtifactContentText("verified output"),
    "link": ArtifactContentLink("https://example.org/report", "report"),
    "file": ArtifactContentFile(
        "object_file",
        "bucket/report.md",
        "report.md",
        "text/markdown",
        "",
        artifact_id="task-art-1",
    ),
}


def event_for(kind, stage_id, artifacts):
    return ProgressEvent(
        kind,
        stage_id,
        artifacts,
        [
            AcceptanceResult(
                "design is complete", kind is E.ACCEPTANCE_SUCCEED, "checked"
            )
        ]
        if kind in {E.ACCEPTANCE_SUCCEED, E.ACCEPTANCE_FAILED}
        else [],
        "execution failed" if kind is E.RUN_FAILED else "",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(PROGRESS_EVENT_TYPES))
@pytest.mark.parametrize(
    "artifact_type,content_kind",
    [(label, shape) for label in ("document", "doc", "FILE") for shape in CONTENTS]
    + [(label, shape) for label in CONTENTS for shape in CONTENTS if label != shape],
)
async def test_invalid_report_type_rejected_before_evidence_receipt_or_state(
    created, kind, artifact_type, content_kind
):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    await h.engine.advance(h.collet.id, h.owner)
    before = h.repository.get_collet(h.collet.id)
    stage = before.current().stages[0]
    before_bytes = encode_snapshot(before)
    event = event_for(
        kind,
        stage.stage_rollout_id,
        [Artifact(artifact_type, "report", CONTENTS[content_kind])],
    )
    context = ReportContext(h.owner, "invalid-artifact-type")
    sends_before = len(h.calls)
    with pytest.raises(Invalid, match=r"artifact.type.*content"):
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

    # Invalid requests do not consume request IDs; corrected artifacts can retry.
    corrected = event_for(
        kind,
        stage.stage_rollout_id,
        [Artifact(content_kind, "report", CONTENTS[content_kind])],
    )
    result = await h.engine.report(corrected, context)
    assert result["accepted"] is True
    assert (
        h.repository.get_collet(h.collet.id).current().stages[0].artifacts
        == corrected.artifacts
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(PROGRESS_EVENT_TYPES))
async def test_three_matching_report_types_persist_and_replay_unchanged(created, kind):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    await h.engine.advance(h.collet.id, h.owner)
    stage = h.repository.get_collet(h.collet.id).current().stages[0]
    artifacts = [
        Artifact(label, "report", content) for label, content in CONTENTS.items()
    ]
    event = event_for(kind, stage.stage_rollout_id, artifacts)
    context = ReportContext(h.owner, "canonical-artifact-types")
    result = await h.engine.report(event, context)
    assert result["accepted"] is True
    assert (
        h.repository.get_collet(h.collet.id).current().stages[0].artifacts == artifacts
    )
    assert await h.engine.report(event, context) == result
