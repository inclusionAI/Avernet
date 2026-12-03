"""Public creation owns static Swarm + human-gated Agent adaptation defaults."""

from copy import deepcopy
from dataclasses import asdict

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    AdjustTypeEnum as A,
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_composition import (
    CompositionRelation,
)
from agentclaw.community.core.task.context_collab.l5_methods.method_policies import (
    SwarmStagesPolicy,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_capabilities import (
    UnavailableMultiRolloutStrategy,
    UnavailableMultiRolloutIsolation,
    UnavailableMultiRolloutNotifications,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_contracts import (
    AdjustmentProposal,
    StagePatch,
)
from agentclaw.community.core.task.context_collab.l5_methods.multi_rollout_policy import (
    AdaptiveUntilAccepted,
    MultiRolloutLimits,
    MultiRolloutMethodPolicy,
)
from agentclaw.community.core.task.context_collab.l6_products.persistence.rollout_models import (
    ProductConfigurationRow,
    ProductIdentityRow,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.configuration import (
    default_composition,
    decode_profile,
    encode_profile,
)
from .helpers import finish, report, saved

STAGES = """stages:
  - name: build
    candidates: [{type: bot, uuid: worker-a}]
    depends_on: []
    acceptance: {condition: tests pass}
"""


async def create_default(h, stages=STAGES):
    h.profile = await h.service.create_product_profile("default-coding", stages)
    h.collet = await h.service.create_product_collet(h.profile.id, "build a feature")
    return saved(h).current_rollout_id


def test_default_composition_is_exact_interactive_multi_nest_static_swarm():
    composition = default_composition()
    root, body = composition.required_methods
    assert (root.profile.method_kind, root.profile.profile_version) == (
        "MultiRollout",
        "1.0",
    )
    assert (body.profile.method_kind, body.profile.profile_version) == ("Swarm", "0.2")
    assert type(root.policy.strategy) is AdaptiveUntilAccepted
    assert root.policy.strategy.feedback_mode == "interactive"
    assert root.policy.strategy.adaptation_ref == "stage-improvement-agent@1"
    assert root.policy.strategy.feedback_timeout_seconds == 2_592_000
    assert asdict(root.policy.limits) == {
        "max_rollouts": 500,
        "max_elapsed_seconds": 2_592_000,
        "max_stage_dispatches": 50_000,
        "max_strategy_calls": 2_000,
        "max_no_progress": 2_000,
    }
    assert (
        type(body.policy) is SwarmStagesPolicy
    )  # no independently writable legacy DAG
    assert body.policy.execution_ref == "openapi-bot/v1"
    assert body.policy.acceptance_ref == "trusted-evidence/v1"
    assert body.policy.overall_acceptance == "stages"
    (edge,) = composition.relations
    assert (edge.source_method, edge.target_method, edge.relation) == (
        "MultiRollout",
        "Swarm",
        CompositionRelation.NEST,
    )
    assert composition.optional_methods == ()
    assert default_composition() == composition
    assert default_composition() is not composition


@pytest.mark.asyncio
async def test_public_creation_persists_default_and_does_not_dispatch_or_call_agent(
    multi,
):
    h = multi
    rid = await create_default(h)
    assert h.profile.composition == default_composition()
    assert h.profile.stages == STAGES
    assert decode_profile(encode_profile(h.profile)) == h.profile
    snapshot = saved(h)
    assert len(snapshot.rollouts) == len(snapshot.multi.candidates) == 1
    assert snapshot.multi.policy == h.profile.composition.required_methods[0].policy
    assert snapshot.multi.phase == "CREATED" and snapshot.current_rollout_id == rid
    assert len(snapshot.multi.plans) == 1
    assert snapshot.specs[0].name == "build"
    assert snapshot.specs[0].depends_on == ()
    assert {b.method_kind for b in snapshot.bindings} == {"MultiRollout", "Swarm"}
    h.bot.send_message.assert_not_awaited()
    h.strategy.propose_adjustment.assert_not_awaited()


@pytest.mark.asyncio
async def test_public_repeated_profile_name_is_idempotent_and_collets_differ(multi):
    h = multi
    first = await h.service.create_product_profile("coding", STAGES)
    second = await h.service.create_product_profile("coding", STAGES)
    assert second == first and first.composition == second.composition
    distinct = await h.service.create_product_profile("coding-2", STAGES)
    assert distinct.id != first.id
    one = await h.service.create_product_collet(first.id, "same request")
    two = await h.service.create_product_collet(first.id, "same request")
    assert one.id != two.id
    assert (
        h.repository.get_collet(one.id).multi.run_id
        != h.repository.get_collet(two.id).multi.run_id
    )
    h.strategy.propose_adjustment.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "port,unavailable",
    [
        ("strategy", UnavailableMultiRolloutStrategy),
        ("isolation", UnavailableMultiRolloutIsolation),
        ("notifications", UnavailableMultiRolloutNotifications),
    ],
)
async def test_profile_storage_does_not_require_runtime_host_capabilities(
    multi, port, unavailable
):
    h = multi
    setattr(h.controller, port, unavailable())
    profile = await h.service.create_product_profile("unavailable", STAGES)
    with h.repository.db.orm_session() as session:
        assert session.query(ProductConfigurationRow).count() == 1
    with pytest.raises(Invalid, match="not installed"):
        await h.service.create_product_collet(profile.id, "requires capabilities")
    with h.repository.db.orm_session() as session:
        assert session.query(ProductConfigurationRow).count() == 1
        assert session.query(ProductIdentityRow).count() == 0
    h.bot.send_message.assert_not_awaited()
    h.strategy.propose_adjustment.assert_not_awaited()


@pytest.mark.asyncio
async def test_default_static_workflow_respects_yaml_dependencies_without_agent_planning(
    multi,
):
    h = multi
    rid = await create_default(h, h.stages)
    assert saved(h).specs[1].depends_on == ("analysis",)
    for name in ("analysis", "implementation"):
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
        h.state["value"] = "final"
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
        stage = next(s for s in saved(h).current().stages if s.name == name)
        assert stage.status is S.RUN_FINISHED
        await h.engine.report(*report(h, stage))
    assert saved(h).multi.phase == "SUCCEEDED"
    assert saved(h).collet.status is S.ACCEPTANCE_SUCCEED
    assert len(h.calls) == 2 and len(saved(h).rollouts) == 1
    h.strategy.propose_adjustment.assert_not_awaited()
    h.strategy.evaluate.assert_not_awaited()
    h.notifications.notify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["acceptance", "runtime"])
@pytest.mark.parametrize("action", [A.RE_DO, A.OPTIMIZE, A.DO_NOTHING, A.SHUTDOWN])
async def test_failure_waits_for_human_then_agent_decides_whether_to_rollout(
    multi, failure, action
):
    h = multi
    rid = await create_default(h)
    if failure == "acceptance":
        await finish(h, rid, False)
    else:
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
        h.state["value"] = "error"
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
    before = saved(h)
    history = deepcopy(before.current())
    assert before.multi.phase == "WAITING_FEEDBACK"
    assert history.status is (
        S.ACCEPTANCE_FAILED if failure == "acceptance" else S.RUN_FAILED
    )
    deadline = before.multi.waiting_until
    for _ in range(2):
        await h.worker.run_once()
    assert len(h.calls) == len(saved(h).rollouts) == 1
    h.notifications.notify.assert_awaited_once()
    h.strategy.propose_adjustment.assert_not_awaited()
    patches = (
        (StagePatch("build", "add the missing regression test"),)
        if action is A.OPTIMIZE
        else ()
    )
    h.strategy.propose_adjustment.return_value = AdjustmentProposal(
        action, "Agent reviewed human feedback", patches
    )
    result = await h.service.interactive(
        rid, "human-review", "the regression is missing"
    )
    assert result.type is action
    assert (
        await h.service.interactive(rid, "human-review", "the regression is missing")
        == result
    )
    h.strategy.propose_adjustment.assert_awaited_once()
    reference, agent_snapshot, feedback, actor = (
        h.strategy.propose_adjustment.await_args.args
    )
    assert reference == "stage-improvement-agent@1"
    assert agent_snapshot.current().rollout_id == rid
    assert feedback == "the regression is missing" and actor == h.owner
    after = saved(h)
    assert after.rollouts[0] == history
    if action in {A.RE_DO, A.OPTIMIZE}:
        assert len(after.rollouts) == 2 and after.current_rollout_id != rid
        assert after.multi.phase == "EXECUTING"
        await finish(h, after.current_rollout_id)
        assert saved(h).multi.phase == "SUCCEEDED"
    elif action is A.DO_NOTHING:
        assert len(after.rollouts) == 1 and after.multi.phase == "WAITING_FEEDBACK"
        assert after.multi.waiting_until == deadline
    else:
        assert len(after.rollouts) == 1 and after.multi.phase == "STOPPED"
        assert after.stopped


@pytest.mark.asyncio
async def test_unknown_dispatch_is_not_human_feedback_or_permission_to_retry(multi):
    h = multi
    rid = await create_default(h)
    h.bot.send_message.side_effect = TimeoutError("delivery unknown")
    with pytest.raises(TimeoutError):
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
    with pytest.raises(Conflict, match="unknown"):
        await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
    snapshot = saved(h)
    assert snapshot.records[0].dispatch_state == "unknown"
    assert snapshot.multi.phase == "EXECUTING"
    assert snapshot.multi.candidates[0].slot
    assert len(snapshot.rollouts) == 1
    h.strategy.propose_adjustment.assert_not_awaited()
    h.notifications.notify.assert_not_awaited()
    h.bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_default_creation_rejects_invalid_static_workflow_before_persistence(
    multi,
):
    with pytest.raises(Invalid):
        await multi.service.create_product_profile("invalid", "stages: []")
    with multi.repository.db.orm_session() as session:
        assert session.query(ProductConfigurationRow).count() == 0
    multi.strategy.propose_adjustment.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("keyword", [False, True])
async def test_python_creation_rejects_removed_composition_argument(multi, keyword):
    with pytest.raises(TypeError):
        if keyword:
            await multi.service.create_product_profile(
                "invalid", stages=STAGES, composition=default_composition()
            )
        else:
            await multi.service.create_product_profile(
                "invalid", default_composition(), STAGES
            )
    with multi.repository.db.orm_session() as session:
        assert session.query(ProductConfigurationRow).count() == 0


@pytest.mark.asyncio
async def test_manual_review_keeps_last_stage_and_controller_pending(
    multi, monkeypatch
):
    from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
        EventTypeEnum as E,
    )
    from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
        ProgressEvent,
    )
    from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
        ReportContext,
    )
    from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
        decode_snapshot,
        encode_snapshot,
    )

    h = multi
    stages = STAGES.replace(
        "depends_on: []", "need_manual_review: true\n    depends_on: []"
    )
    rid = await create_default(h, stages)
    await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
    stage = saved(h).current().stages[0]
    result = await h.engine.report(
        ProgressEvent(E.RUN_FINISHED, stage.stage_rollout_id, [], [], ""),
        ReportContext(h.owner, "completed-awaiting-human"),
    )
    pending = decode_snapshot(encode_snapshot(saved(h)))
    assert result["type"] == "RUN_FINISHED"
    assert pending.specs[0].need_manual_review is True
    assert pending.current().status is S.RUN_FINISHED
    # The active MultiRollout controller remains RUNNING while review is pending.
    assert pending.collet.status is S.RUNNING
    assert pending.multi.phase not in {"SUCCEEDED", "WAITING_FEEDBACK", "FAILED"}
    assert len(pending.rollouts) == len(h.calls) == 1
    await h.engine.advance(h.collet.id, h.owner, rollout_id=rid)
    h.bot.get_session_runtime_status.assert_not_awaited()
    assert saved(h).current().stages[0].status is S.RUN_FINISHED
    from agentclaw.community.core.task.context_collab.l5_methods import rollout_engine

    review_time = pending.records[0].lease_until + 1
    assert review_time < pending.multi.deadline
    monkeypatch.setattr(rollout_engine, "time", lambda: review_time)
    await h.engine.report(*report(h, stage, request="human-approved"))
    assert saved(h).multi.phase == "SUCCEEDED"
    assert saved(h).collet.status is S.ACCEPTANCE_SUCCEED


@pytest.mark.asyncio
async def test_default_budgets_cover_thousandth_interaction_and_failure_headroom(multi):
    h = multi
    rid = await create_default(h)
    await finish(h, rid, False)
    snapshot = saved(h)
    # Model the budget boundary without 999 redundant provider/SQL calls. The
    # shared no-progress counter also includes preceding repeated failures.
    snapshot.multi.strategy_calls = 999
    snapshot.multi.strategy_attempts = [
        {
            "key": f"prior-{ordinal}",
            "kind": "interactive",
            "fence": f"prior-fence-{ordinal}",
            "generation": snapshot.multi.generation,
            "ordinal": ordinal,
            "started_at": snapshot.multi.created_at,
            "state": "committed",
            "elapsed_ms": 0,
        }
        for ordinal in range(1, 1_000)
    ]
    snapshot.multi.no_progress = 1_498
    h.repository.save(snapshot, snapshot.revision)
    h.strategy.propose_adjustment.return_value = AdjustmentProposal(
        A.DO_NOTHING, "继续澄清需求"
    )
    result = await h.service.interactive(rid, "feedback-1000", "先讨论，不要重跑")
    after = saved(h)
    assert result.type is A.DO_NOTHING
    assert after.multi.strategy_calls == 1_000
    assert after.multi.no_progress == 1_499
    assert after.multi.phase == "WAITING_FEEDBACK"
    assert len(after.rollouts) == 1
    assert await h.service.interactive(rid, "feedback-1000", "先讨论，不要重跑") == result
    assert saved(h).multi.strategy_calls == 1_000
    h.strategy.propose_adjustment.assert_awaited_once()


@pytest.mark.asyncio
async def test_new_defaults_do_not_reconfigure_an_existing_profile_or_running_task(multi):
    h = await multi.create(
        MultiRolloutMethodPolicy(
            strategy=AdaptiveUntilAccepted("interactive", "stage-agent@1", 600),
            limits=MultiRolloutLimits(
                max_rollouts=4,
                max_elapsed_seconds=3600,
                max_stage_dispatches=20,
                max_strategy_calls=8,
                max_no_progress=2,
            ),
            isolation_ref="isolated-workspace@1",
        )
    )
    before = saved(h)
    existing = await h.service.create_product_profile(h.profile.name, h.profile.stages)
    after = saved(h)
    assert existing == h.profile
    assert existing.composition != default_composition()
    assert after.multi.policy == before.multi.policy
    assert after.multi.policy.limits.max_rollouts == 4
    assert after.multi.policy.strategy.feedback_timeout_seconds == 600
    assert after.multi.deadline == before.multi.deadline
