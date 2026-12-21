from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    RecoveryAssessment,
    RecoveryFollowup,
    RecoveryIntervention,
    RecoveryScanBatch,
    RecoveryTarget,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery import (
    HealthVerdict,
    SessionCheckpoint,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery_analysis import (
    LLMRecoveryHealthAnalyzer,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery_service import (
    LongRunningRecoverySupervisor,
)
from agentclaw.community.core.task.context_collab.l1_interoperate_deliver.openapi_bot_delivery import (
    BotSessionRuntimeStatus,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    SessionRoute,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
)

NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


def target() -> RecoveryTarget:
    return RecoveryTarget(
        collet_id=1,
        rollout_id=2,
        stage_id=3,
        stage_key="node_1",
        stage_name="implementation",
        state_entry_id="dispatch-1",
        state_entered_at=NOW - timedelta(hours=2),
        route=SessionRoute(
            provider="openapi_bot",
            session_id="session-1",
            bot_id="worker",
            owner_id="owner",
            lifecycle_stage="online",
            run_id="run-1",
        ),
    )


def checkpoint(*, run="run-1", seq=10, digest="old", work=1):
    return SessionCheckpoint(run, "running", seq, digest, work)


@pytest.mark.asyncio
async def test_analyzer_provider_failure_is_inconclusive():
    delivery = SimpleNamespace(
        get_session_runtime_status=AsyncMock(side_effect=RuntimeError("private")),
        get_session_messages=AsyncMock(),
    )
    llm = SimpleNamespace(summarize=AsyncMock())

    observed, assessment = await LLMRecoveryHealthAnalyzer(
        delivery, llm
    ).checkpoint_and_assess(target())

    assert observed == SessionCheckpoint(None, None, None, "", 0)
    assert assessment == RecoveryAssessment(
        HealthVerdict.INCONCLUSIVE.value, "provider_query_failed"
    )
    llm.summarize.assert_not_awaited()


@pytest.mark.asyncio
async def test_analyzer_counts_only_assistant_and_tool_work_messages():
    messages = [
        {"role": "user", "content": "please continue"},
        {"role": "assistant", "content": "implemented module"},
        {"role": "tool", "content": {"text": "tests passed"}},
        {"role": "assistant", "content": "   "},
    ]
    delivery = SimpleNamespace(
        get_session_runtime_status=AsyncMock(
            return_value=BotSessionRuntimeStatus(
                session_id="session-1",
                found=True,
                run_id="run-1",
                state="running",
                started_at=1,
                last_event_seq=12,
            )
        ),
        get_session_messages=AsyncMock(return_value=messages),
    )
    llm = SimpleNamespace(
        summarize=AsyncMock(
            return_value='{"verdict":"HEALTHY_PROGRESSING","reason":"still working"}'
        )
    )

    observed, assessment = await LLMRecoveryHealthAnalyzer(
        delivery, llm
    ).checkpoint_and_assess(target())

    assert observed.run_id == "run-1"
    assert observed.last_event_seq == 12
    assert observed.work_message_count == 2
    assert len(observed.message_digest) == 64
    assert assessment.verdict == HealthVerdict.HEALTHY_PROGRESSING.value


class FollowupRepository:
    def __init__(
        self,
        followup: RecoveryFollowup,
        next_intervention: RecoveryIntervention | None,
    ) -> None:
        self.followup = followup
        self.next_intervention = next_intervention
        self.decisions: list[str] = []
        self.finished: list[tuple[str, str, datetime]] = []

    def claim_due_followups(self, now, limit):
        result, self.followup = ([self.followup] if self.followup else []), None
        return result

    def finish_followup(self, followup, assessment, current, decision, now):
        self.decisions.append(decision)
        return self.next_intervention if decision == "retry" else None

    def finish_intervention(self, intervention, outcome, detail, now):
        self.finished.append((outcome, detail, now))

    def scan_recovery(self, after_id, limit, now):
        return RecoveryScanBatch((), 0)


@pytest.mark.asyncio
async def test_planner_success_without_new_session_work_retries_after_followup():
    baseline = checkpoint()
    followup = RecoveryFollowup(
        1, "incident-1", "intervention-1", 1, "claim-1", baseline, target(), False
    )
    second = RecoveryIntervention(
        "incident-1", "intervention-2", "action-2", 2, target(), baseline, NOW
    )
    repository = FollowupRepository(followup, second)
    analyzer = SimpleNamespace(
        checkpoint_and_assess=AsyncMock(
            return_value=(
                checkpoint(),
                RecoveryAssessment(
                    HealthVerdict.HEALTHY_PROGRESSING.value, "planner says healthy"
                ),
            )
        )
    )
    products = SimpleNamespace(
        interactive=AsyncMock(
            return_value=InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")
        )
    )

    result = await LongRunningRecoverySupervisor(
        repository, products, analyzer, clock=lambda: NOW
    ).run_once()

    assert repository.decisions == ["retry"]
    products.interactive.assert_awaited_once()
    assert products.interactive.await_args.args[:2] == (2, "action-2")
    assert repository.finished == [("sent", "DO_NOTHING", NOW)]
    assert result["interventions"] == 1
    assert result["recovered"] == 0


@pytest.mark.asyncio
async def test_new_session_work_is_required_to_close_followup():
    baseline = checkpoint()
    followup = RecoveryFollowup(
        1, "incident-1", "intervention-1", 1, "claim-1", baseline, target(), False
    )
    repository = FollowupRepository(followup, None)
    analyzer = SimpleNamespace(
        checkpoint_and_assess=AsyncMock(
            return_value=(
                checkpoint(seq=11, digest="new", work=2),
                RecoveryAssessment(
                    HealthVerdict.STALLED_RECOVERABLE.value, "model was pessimistic"
                ),
            )
        )
    )
    products = SimpleNamespace(interactive=AsyncMock())

    result = await LongRunningRecoverySupervisor(
        repository, products, analyzer, clock=lambda: NOW
    ).run_once()

    assert repository.decisions == ["recovered"]
    products.interactive.assert_not_awaited()
    assert result["recovered"] == 1
