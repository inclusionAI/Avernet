"""Trusted internal progress Service API, separate from product operations."""

from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
    RolloutEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)


@runtime_checkable
class RolloutProgressServiceProtocol(Protocol):
    async def report_internal(self, event: RolloutEvent, request_id: str) -> dict:
        """Accept trusted internal ingress and derive the actor from persisted state.

        The HTTP boundary is deployment-network trusted and does not resolve a
        user login. Delivery delegates to this method instead of accepting an
        actor claim. The implementation resolves the stage, binds the stored
        product owner as the ``product_progress`` actor, then retains all
        allocation, evidence and CAS checks. Execution facts need a live lease;
        trusted human review of an already completed manual-review Stage does
        not. Replays are keyed by the server-derived actor and the unchanged
        request/event pair.
        """
        ...

    async def report(self, event: ProgressEvent, context: ReportContext) -> dict:
        """Accept a fact under explicit trusted actor/scope plus allocation and CAS fences.

        Explicit library callers bind their own trusted actor and the middleware
        tenant, never body identity claims. Any authenticated human actor in the
        current scope may report without product ownership; Bot library callers
        still require executor/evidence authority. Receipts and audit retain the
        supplied caller, while the HTTP route uses ``report_internal`` above.
        ReportContext carries only actor and request_id. Callers supply neither
        attempt nor aggregate revision: the service resolves the stage's stored
        execution allocation and captures the loaded revision for atomic CAS.
        Successor executions have new stage IDs; an old stage report cannot target
        its successor. Receipt identity still includes the event and stored
        attempt, not the server revision; existing revision-free receipts and
        identical retries replay the original result even after other writes.
        New facts accept only artifact.type = text, link or file, matching the
        exact ArtifactContentText, ArtifactContentLink or ArtifactContentFile
        shape respectively. Unknown labels (including document) and mismatches
        fail before evidence verification or state/receipt writes; no display-only
        normalization substitutes for ingress validation. Historical labels remain
        readable and exact already-committed receipts replay unchanged.
        Every file-content artifact in a new fact must carry the upload's nonempty
        content.artifact_id, regardless of its display type or event type. This
        is enforced before evidence verification or state/receipt writes, including
        for library callers. Historical stored files remain readable, and an exact
        already-committed receipt replays before the new-fact requirement; no ID is
        invented from a filename, Stage ID or storage path. This requirement checks
        presence/shape, not whether a reported locator matches an upload record.
        For every accepted progress event, an empty artifacts list preserves
        the Stage's existing artifacts; a nonempty list fully replaces them,
        never merges or appends. Empty reports cannot clear existing output.
        This includes human acceptance after RUN_FINISHED. Evidence validation,
        audit and receipt identity retain the originally submitted event, not
        a rewritten event containing the preserved output; identical retries
        replay without reapplying the update. Acceptance/error fields retain
        their existing update semantics.
        RUN_FINISHED records execution completion and artifacts with empty
        acceptances. It requires a trusted human or the allocated executor,
        persists no approval and never queues successor advancement. A Stage
        with need_manual_review=true then waits for a separate review event;
        worker observation cannot regress its committed completion. Reviewer
        identity is still governed by the existing trusted ingress/caller policy,
        not by the YAML flag itself. A trusted human's acceptance of that
        completed Stage may outlive its execution lease, but still requires a
        delivered, non-revoked allocation and all deadline/evidence/CAS checks;
        executor reports and other Stages retain the live-lease requirement.
        After a valid delivered allocation, ACCEPTANCE_SUCCEED and
        ACCEPTANCE_FAILED may transition a stage directly from CREATE, RUNNING or
        RUN_FINISHED. Both persist the verified business result without waiting
        for provider completion or synthesizing RUN_FINISHED. Only successful
        acceptance enables successor advancement; failure follows the configured
        failure/feedback policy.
        A competing uncommitted write may still conflict; retry the unchanged
        request, never bypass allocation,
        terminal/stopped execution, deadline or evidence checks.
        """
        ...
