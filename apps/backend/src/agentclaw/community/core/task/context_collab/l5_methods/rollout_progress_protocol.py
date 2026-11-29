"""Independent authenticated progress Service API, separate from product operations."""

from typing import Protocol, runtime_checkable

from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)


@runtime_checkable
class RolloutProgressServiceProtocol(Protocol):
    async def report(self, event: ProgressEvent, context: ReportContext) -> dict:
        """Accept a fact under trusted actor/scope plus allocation and CAS fences.

        Delivery binds the normal authenticated user and the middleware tenant,
        never body identity claims. Any authenticated user in the current scope
        may report without product ownership; Bot library callers still require
        executor/evidence authority. Receipts and audit retain the actual caller.
        ReportContext carries only actor and request_id. Callers supply neither
        attempt nor aggregate revision: the service resolves the stage's stored
        execution allocation and captures the loaded revision for atomic CAS.
        Successor executions have new stage IDs; an old stage report cannot target
        its successor. Receipt identity still includes the event and stored
        attempt, not the server revision; existing revision-free receipts and
        identical retries replay the original result even after other writes.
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
