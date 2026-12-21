import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    actor_context_scope,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.contracts import (
    HARNESS_ACTOR,
    RecoveryAssessment,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery import (
    HealthVerdict,
    SessionCheckpoint,
)
from agentclaw.community.core.task.context_collab.g2_keep_reliable_live.harness.recovery_service import (
    LongRunningRecoverySupervisor,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum,
    StatusEnum,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.collet_recovery import (
    SqlColletRecoveryRepository,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
    ColletRolloutRow,
    ColletRow,
    EventRow,
    StageRolloutRow,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.runtime_event_writer import (
    append_stage_event,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.contracts import (
    InteractiveResult,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    load,
)
from tests.community.repository.task.context_collab.collet_harness_support import (
    NOW,
    age_state,
)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class StalledAnalyzer:
    def __init__(self):
        self.checkpoint = SessionCheckpoint("run-1", "running", 10, "same", 1)
        self.calls = 0

    async def checkpoint_and_assess(self, target):
        self.calls += 1
        return self.checkpoint, RecoveryAssessment(
            HealthVerdict.STALLED_RECOVERABLE.value, "session made no progress"
        )


def recovery_events(h, suffix):
    with h.db.orm_session() as session:
        return [
            row.payload
            for row in (
                session.query(EventRow)
                .filter_by(event_kind=f"product_runtime.harness.recovery.{suffix}")
                .order_by(EventRow.id)
                .all()
            )
        ]


@pytest.mark.asyncio
async def test_recovery_scan_is_strictly_after_one_hour(supervised):
    h = supervised
    store = SqlColletRecoveryRepository(h.repo)

    age_state(h, timedelta(hours=1))
    with actor_context_scope(HARNESS_ACTOR):
        assert store.scan_recovery(0, 50, NOW).targets == ()

    age_state(h, timedelta(hours=1, seconds=1))
    with actor_context_scope(HARNESS_ACTOR):
        batch = store.scan_recovery(0, 50, NOW)
    assert len(batch.targets) == 1
    assert batch.targets[0].collet_id == h.collet.id
    assert batch.targets[0].stage_id == h.rollout.stages[0].stage_rollout_id


@pytest.mark.asyncio
async def test_recent_resume_resets_the_one_hour_recovery_age(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    with h.db.orm_session() as session:
        root = session.get(ColletRow, h.collet.id)
        rollout = session.get(ColletRolloutRow, h.rollout.rollout_id)
        stage = session.get(StageRolloutRow, h.rollout.stages[0].stage_rollout_id)
        dispatched = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=root.collab_context_id,
                collet_stage_rollout_id=stage.id,
                event_kind="product_runtime.stage.dispatched",
            )
            .one()
        )
        payload = load(dispatched.payload)
        payload["revision"] = int(payload["revision"]) + 1
        payload["run_id"] = "run-resumed"
        payload["route"] = {**payload["route"], "run_id": "run-resumed"}
        append_stage_event(
            session, h.repo._axes(), root, rollout, stage, "resumed", payload
        )
        session.flush()
        resumed = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=root.collab_context_id,
                collet_stage_rollout_id=stage.id,
                event_kind="product_runtime.stage.resumed",
            )
            .one()
        )
        resumed.gmt_create = NOW - timedelta(minutes=30)
        resumed.occurred_at = NOW - timedelta(minutes=30)

    with actor_context_scope(HARNESS_ACTOR):
        batch = SqlColletRecoveryRepository(h.repo).scan_recovery(0, 50, NOW)

    assert batch.targets == ()


@pytest.mark.asyncio
async def test_three_interventions_each_get_full_followup_before_atomic_block(
    supervised,
):
    h = supervised
    age_state(h, timedelta(hours=2))
    clock = Clock()
    analyzer = StalledAnalyzer()
    products = SimpleNamespace(
        interactive=AsyncMock(
            return_value=InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")
        )
    )
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo), products, analyzer, clock=clock
    )
    with h.db.orm_session() as session:
        initial_version = session.get(ColletRow, h.collet.id).context_version

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    first = await tick()
    assert first["interventions"] == 1
    assert products.interactive.await_count == 1

    clock.now = NOW + timedelta(minutes=4, seconds=59)
    early = await tick()
    assert early["followups"] == 0
    assert products.interactive.await_count == 1

    clock.now = NOW + timedelta(minutes=5)
    second = await tick()
    assert second["followups"] == 1
    assert second["interventions"] == 1
    assert products.interactive.await_count == 2

    clock.now = NOW + timedelta(minutes=10)
    third = await tick()
    assert third["followups"] == 1
    assert third["interventions"] == 1
    assert products.interactive.await_count == 3

    clock.now = NOW + timedelta(minutes=14, seconds=59)
    before_third_followup = await tick()
    assert before_third_followup["followups"] == 0
    with h.db.orm_session() as session:
        assert session.get(ColletRow, h.collet.id).status == StatusEnum.RUNNING.value

    clock.now = NOW + timedelta(minutes=15)
    blocked = await tick()
    assert blocked["followups"] == 1
    assert blocked["blocked"] == 1
    assert products.interactive.await_count == 3

    with h.db.orm_session() as session:
        root = session.get(ColletRow, h.collet.id)
        rollout = session.get(ColletRolloutRow, h.rollout.rollout_id)
        stage = session.get(StageRolloutRow, h.rollout.stages[0].stage_rollout_id)
        assert root.status == StatusEnum.RUN_BLOCKED.value
        assert rollout.status == StatusEnum.RUN_BLOCKED.value
        assert stage.status == StatusEnum.RUN_BLOCKED.value
        assert "three interventions" in stage.error_msg
        assert len(stage.error_msg) <= 500
        assert root.context_version == initial_version + 1

    interventions = recovery_events(h, "intervention")
    assert [json.loads(payload)["attempt"] for payload in interventions] == [
        1,
        2,
        3,
    ]
    assert len(recovery_events(h, "followup_checked")) == 3
    assert len(recovery_events(h, "blocked")) == 1
    assert len(recovery_events(h, "intervention_result")) == 3
    for encoded in recovery_events(h, "health_checked") + recovery_events(
        h, "followup_checked"
    ):
        payload = json.loads(encoded)
        assert "messages" not in payload
        assert "session made no progress" not in encoded or "reason" in payload


@pytest.mark.asyncio
async def test_failed_intervention_is_revisited_after_five_minutes(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    clock = Clock()
    interactive = AsyncMock(side_effect=RuntimeError("provider unavailable"))
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo),
        SimpleNamespace(interactive=interactive),
        StalledAnalyzer(),
        clock=clock,
    )

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    first = await tick()
    assert first["interventions"] == 1
    assert interactive.await_count == 1

    clock.now = NOW + timedelta(minutes=4, seconds=59)
    assert (await tick())["followups"] == 0

    clock.now = NOW + timedelta(minutes=5)
    second = await tick()
    assert second["followups"] == 1
    assert second["interventions"] == 1
    assert interactive.await_count == 2
    outcomes = [
        json.loads(value)["outcome"]
        for value in recovery_events(h, "intervention_result")
    ]
    assert outcomes == ["unknown", "unknown"]


@pytest.mark.asyncio
async def test_followup_waits_five_minutes_after_intervention_returns(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    clock = Clock()

    async def delayed_interactive(*args):
        clock.now = NOW + timedelta(minutes=2)
        return InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")

    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo),
        SimpleNamespace(interactive=AsyncMock(side_effect=delayed_interactive)),
        StalledAnalyzer(),
        clock=clock,
    )

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    first = await tick()
    assert first["interventions"] == 1

    clock.now = NOW + timedelta(minutes=5)
    too_early = await tick()
    assert too_early["followups"] == 0

    clock.now = NOW + timedelta(minutes=7)
    due = await tick()
    assert due["followups"] == 1


@pytest.mark.asyncio
async def test_committed_stage_progress_proves_intervention_recovery(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    clock = Clock()
    products = SimpleNamespace(
        interactive=AsyncMock(
            return_value=InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")
        )
    )
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo), products, StalledAnalyzer(), clock=clock
    )

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    first = await tick()
    assert first["interventions"] == 1
    with h.db.orm_session() as session:
        root = session.get(ColletRow, h.collet.id)
        rollout = session.get(ColletRolloutRow, h.rollout.rollout_id)
        stage = session.get(StageRolloutRow, h.rollout.stages[0].stage_rollout_id)
        revision = int(root.context_version) + 1
        append_stage_event(
            session,
            h.repo._axes(),
            root,
            rollout,
            stage,
            "progress",
            {"revision": revision, "status": StatusEnum.RUNNING.value},
        )

    clock.now = NOW + timedelta(minutes=5)
    recovered = await tick()

    assert recovered["followups"] == 1
    assert recovered["recovered"] == 1
    assert recovered["interventions"] == 0
    assert products.interactive.await_count == 1


@pytest.mark.asyncio
async def test_inconclusive_probe_rechecks_without_consuming_an_attempt(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    clock = Clock()
    analyzer = SimpleNamespace(
        calls=0,
    )

    async def assess(target):
        analyzer.calls += 1
        return SessionCheckpoint(None, None, None, "", 0), RecoveryAssessment(
            HealthVerdict.INCONCLUSIVE.value, "provider_query_failed"
        )

    analyzer.checkpoint_and_assess = assess
    products = SimpleNamespace(interactive=AsyncMock())
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo), products, analyzer, clock=clock
    )

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    await tick()
    assert analyzer.calls == 1
    assert not recovery_events(h, "intervention")

    clock.now = NOW + timedelta(minutes=4, seconds=59)
    await tick()
    assert analyzer.calls == 1

    clock.now = NOW + timedelta(minutes=5)
    await tick()
    assert analyzer.calls == 2
    products.interactive.assert_not_awaited()
    assert not recovery_events(h, "intervention")


@pytest.mark.asyncio
async def test_active_recovery_incident_suppresses_legacy_idle_intervention(supervised):
    h = supervised
    age_state(h, timedelta(hours=3))
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo),
        SimpleNamespace(
            interactive=AsyncMock(
                return_value=InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")
            )
        ),
        StalledAnalyzer(),
        clock=lambda: NOW,
    )
    with actor_context_scope(HARNESS_ACTOR):
        await supervisor.run_once()

    h.bot.send_message.reset_mock()
    result = await h.harness.run_once()

    assert result["sent"] == 0
    assert result["skipped"] == 1
    h.interactive.assert_not_awaited()
    h.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_recovery_scan_cursor_advances_past_active_incident(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo),
        SimpleNamespace(
            interactive=AsyncMock(
                return_value=InteractiveResult(AdjustTypeEnum.DO_NOTHING, "ack")
            )
        ),
        StalledAnalyzer(),
        clock=lambda: NOW,
    )
    with actor_context_scope(HARNESS_ACTOR):
        await supervisor.run_once(limit=1)
    with actor_context_scope(h.owner):
        later = await h.products.create_product_collet(h.profile.id, "later task")
        later_rollout = h.adapter.get_collet(later.id).current()
    with h.db.orm_session() as session:
        event = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=f"product-v2:{later.id}",
                collet_rollout_id=later_rollout.rollout_id,
                event_kind="product_runtime.stage.dispatched",
            )
            .one()
        )
        event.gmt_create = NOW - timedelta(hours=2)
        event.occurred_at = NOW - timedelta(hours=2)

    store = SqlColletRecoveryRepository(h.repo)
    with actor_context_scope(HARNESS_ACTOR):
        skipped = store.scan_recovery(0, 1, NOW)
        visible = store.scan_recovery(skipped.next_after_id, 1, NOW)

    assert skipped.targets == ()
    assert skipped.next_after_id == h.collet.id
    assert [target.collet_id for target in visible.targets] == [later.id]


@pytest.mark.asyncio
async def test_recovery_scan_filters_due_work_before_pagination(supervised):
    h = supervised
    with actor_context_scope(h.owner):
        later = await h.products.create_product_collet(h.profile.id, "later task")
        later_rollout = h.adapter.get_collet(later.id).current()
    with h.db.orm_session() as session:
        event = (
            session.query(EventRow)
            .filter_by(
                collab_context_id=f"product-v2:{later.id}",
                collet_rollout_id=later_rollout.rollout_id,
                event_kind="product_runtime.stage.dispatched",
            )
            .one()
        )
        event.gmt_create = NOW - timedelta(hours=2)
        event.occurred_at = NOW - timedelta(hours=2)

    with actor_context_scope(HARNESS_ACTOR):
        batch = SqlColletRecoveryRepository(h.repo).scan_recovery(0, 1, NOW)

    assert [target.collet_id for target in batch.targets] == [later.id]


@pytest.mark.asyncio
async def test_successor_rollout_keeps_incident_and_advances_attempt(supervised):
    h = supervised
    age_state(h, timedelta(hours=2))
    proposal = json.loads(h.bot.get_run.return_value["result"]["content"])
    proposal.update(action="RE_DO", adjustment="retry task")
    proposal["stages"][0].update(action="RE_DO", adjustment="retry")
    h.bot.get_run.return_value["result"]["content"] = json.dumps(proposal)
    clock = Clock()
    supervisor = LongRunningRecoverySupervisor(
        SqlColletRecoveryRepository(h.repo),
        h.products,
        StalledAnalyzer(),
        clock=clock,
    )

    async def tick():
        with actor_context_scope(HARNESS_ACTOR):
            return await supervisor.run_once()

    first = await tick()
    assert first["interventions"] == 1
    with actor_context_scope(h.owner):
        successor = h.adapter.get_collet(h.collet.id).current()
    assert successor.rollout_id != h.rollout.rollout_id

    clock.now = NOW + timedelta(minutes=5)
    second = await tick()
    assert second["followups"] == 1
    assert second["interventions"] == 1

    interventions = [json.loads(value) for value in recovery_events(h, "intervention")]
    assert [value["attempt"] for value in interventions] == [1, 2]
    assert len({value["incident_id"] for value in interventions}) == 1
