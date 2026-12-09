"""Empty progress artifact lists preserve prior output; nonempty lists replace it."""

from dataclasses import replace

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentFile,
    ArtifactContentLink,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum as E,
    PROGRESS_EVENT_TYPES,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", list(PROGRESS_EVENT_TYPES))
@pytest.mark.parametrize(
    "stored_artifacts",
    [
        [],
        [Artifact("text", "original-text", ArtifactContentText("original output"))],
        [
            Artifact(
                "link",
                "original-link",
                ArtifactContentLink("https://example.com/result", "original result"),
            )
        ],
        [
            Artifact(
                "file",
                "original-file",
                ArtifactContentFile(
                    "object_file",
                    "bucket/report.md",
                    "report.md",
                    "text/markdown",
                    "",
                    "uploaded-file-id",
                ),
            )
        ],
    ],
    ids=["empty", "text", "link", "file"],
)
@pytest.mark.parametrize(
    "replace_artifacts", [False, True], ids=["preserve", "replace"]
)
async def test_progress_artifact_updates_preserve_receipt_identity(
    created, kind, stored_artifacts, replace_artifacts
):
    h = created
    await h.engine.advance(h.collet.id, h.owner)
    stage_id = h.repository.get_collet(h.collet.id).current().stages[0].stage_rollout_id
    await h.engine.report(
        ProgressEvent(E.RUN_FINISHED, stage_id, stored_artifacts, [], ""),
        ReportContext(h.owner, "initial-completion"),
    )
    submitted = (
        [Artifact("text", "replacement", ArtifactContentText("reviewed output"))]
        if replace_artifacts
        else []
    )
    acceptances = (
        [
            AcceptanceResult(
                "design is complete", kind is E.ACCEPTANCE_SUCCEED, "reviewed"
            )
        ]
        if kind in {E.ACCEPTANCE_SUCCEED, E.ACCEPTANCE_FAILED}
        else []
    )
    event = ProgressEvent(
        kind,
        stage_id,
        submitted,
        acceptances,
        "execution failed" if kind is E.RUN_FAILED else "",
    )
    original_event = event.to_dict()
    context = ReportContext(h.owner, "followup-report")
    result = await h.engine.report(event, context)
    after = h.repository.get_collet(h.collet.id)
    stage = after.current().stages[0]
    assert stage.artifacts == (submitted if replace_artifacts else stored_artifacts)
    assert stage.status.value == kind.value
    assert stage.acceptances == acceptances
    assert stage.error_msg == event.error_msg
    assert event.to_dict() == original_event
    record = next(r for r in after.records if r.stage_id == stage_id)
    assert (
        h.repository.replay(
            context.request_id,
            "progress",
            {"event": original_event, "attempt": record.attempt},
            h.owner,
        )
        == result
    )
    assert await h.engine.report(event, context) == result
    replayed = h.repository.get_collet(h.collet.id)
    assert replayed.revision == after.revision
    assert replayed.current().stages[0].artifacts == stage.artifacts
    assert len(h.calls) == 1
    if kind in {E.ACCEPTANCE_SUCCEED, E.ACCEPTANCE_FAILED}:
        h.evidence.verify.assert_awaited_once()
        assert h.evidence.verify.await_args.args[3] == submitted
    else:
        h.evidence.verify.assert_not_awaited()
    if not replace_artifacts and stored_artifacts:
        # Equal resulting state does not make different report payloads identical.
        with pytest.raises(Conflict):
            await h.engine.report(replace(event, artifacts=stored_artifacts), context)
        assert h.repository.get_collet(h.collet.id).revision == after.revision
