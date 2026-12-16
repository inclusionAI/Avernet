"""Manual review is a frozen Stage policy, not automatic business acceptance."""

import json

import pytest
import yaml

from agentclaw.community.core.errors import Forbidden
from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabValidationError as Invalid,
    ContextCollabVersionConflict as Conflict,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.artifact import (
    Artifact,
    ArtifactContentText,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.acceptance_result import (
    AcceptanceResult,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.product_status import (
    EventTypeEnum as E,
    StatusEnum as S,
)
from agentclaw.community.core.task.context_collab.l4_context_primitives.progress_event import (
    ProgressEvent,
)
from agentclaw.community.core.task.context_collab.l5_methods.rollout_contracts import (
    ReportContext,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.profile_config_yaml import (
    decode_config,
    encode_config,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.snapshot_codec import (
    decode_snapshot,
    encode_snapshot,
)
from agentclaw.community.core.task.context_collab.l6_products.product_profile_service.stages_yaml import (
    compile_stages,
)

from .helpers import persist_profile


@pytest.mark.parametrize("flag", [True, False])
@pytest.mark.parametrize("review_required", [True, False])
def test_manual_review_yaml_and_profile_config_roundtrip(
    runtime, flag, review_required
):
    stages = runtime.stages.replace(
        "depends_on: []",
        f"need_manual_review: {str(flag).lower()}\n"
        f"    review_required: {str(review_required).lower()}\n    depends_on: []",
    )
    specs = compile_stages(stages)
    assert specs[0].review_required is review_required
    assert specs[0].need_manual_review is flag
    assert specs[1].need_manual_review is False
    wire = encode_config(runtime.composition, stages)
    assert yaml.safe_load(wire)["stages"][0].get("need_manual_review", False) is flag
    composition, restored = decode_config(wire)
    assert composition == runtime.composition
    assert compile_stages(restored) == specs


def test_legacy_stage_yaml_defaults_to_no_manual_review(runtime):
    assert all(s.need_manual_review is False for s in compile_stages(runtime.stages))
    explicit_false = runtime.stages.replace(
        "depends_on: []", "need_manual_review: false\n    depends_on: []"
    )
    assert encode_config(runtime.composition, runtime.stages) == encode_config(
        runtime.composition, explicit_false
    )
    assert "need_manual_review" not in encode_config(
        runtime.composition, runtime.stages
    )


@pytest.mark.parametrize("value", ['"true"', '"false"', "null", "0", "1", "[]", "{}"])
def test_manual_review_does_not_coerce_invalid_yaml_values(runtime, value):
    stages = runtime.stages.replace(
        "depends_on: []", f"need_manual_review: {value}\n    depends_on: []"
    )
    with pytest.raises(Invalid, match="need_manual_review"):
        compile_stages(stages)


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [True, False])
async def test_review_policy_survives_sql_snapshot_and_is_dispatched(runtime, flag):
    h = runtime
    stages = h.stages.replace(
        "depends_on: []", f"need_manual_review: {str(flag).lower()}\n    depends_on: []"
    )
    profile = persist_profile(h, "review-policy", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "prepare a design")
    before = h.repository.get_collet(collet.id)
    restored = decode_snapshot(encode_snapshot(before))
    assert restored.specs == before.specs
    assert restored.specs[0].need_manual_review is flag
    assert restored.specs[1].need_manual_review is False

    await h.engine.advance(collet.id, h.owner)
    message = h.calls[0]["message"]
    first = h.repository.get_collet(collet.id).current().stages[0]
    assert first.input == message
    assert f"need_manual_review={str(flag).lower()}" in message
    assert f"--need-manual-review {str(flag).lower()}" in message
    if flag:
        assert "event.type=RUN_FINISHED" in message
        assert "等待人工审批" in message
    else:
        assert "ACCEPTANCE_SUCCEED" in message
        assert "ACCEPTANCE_FAILED" in message


@pytest.mark.asyncio
async def test_stage_instruction_survives_sql_snapshot_and_is_dispatched_first(runtime):
    h = runtime
    instruction = "Read the original request before completing this stage."
    stages = h.stages.replace(
        "depends_on: []", f"stage_instruction: {instruction}\n    depends_on: []"
    )
    wire = encode_config(h.composition, stages)
    assert yaml.safe_load(wire)["stages"][0]["stage_instruction"] == instruction
    profile = persist_profile(h, "stage-instruction", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "prepare a design")
    before = h.repository.get_collet(collet.id)
    restored = decode_snapshot(encode_snapshot(before))
    assert restored.specs == before.specs
    assert restored.specs[0].stage_instruction == instruction
    assert restored.specs[1].stage_instruction == ""

    await h.engine.advance(collet.id, h.owner)
    stage = h.repository.get_collet(collet.id).current().stages[0]
    message = h.calls[0]["message"]
    assert stage.input == message
    assert message.startswith(f"你的任务描述：\n{instruction}\nprepare a design\n")


@pytest.mark.asyncio
async def test_old_snapshot_defaults_and_rejects_corrupt_stage_instruction(
    created,
):
    saved = created.repository.get_collet(created.collet.id)
    data = json.loads(encode_snapshot(saved))
    for spec in data["specs"]:
        spec.pop("stage_instruction", None)
    legacy_wire = json.dumps(data)
    assert all(
        stage.stage_instruction == "" for stage in decode_snapshot(legacy_wire).specs
    )
    data["specs"][0]["stage_instruction"] = 123
    with pytest.raises(Invalid, match="stage_instruction"):
        decode_snapshot(json.dumps(data))


@pytest.mark.asyncio
async def test_old_snapshot_defaults_and_rejects_corrupt_review_policy(created):
    saved = created.repository.get_collet(created.collet.id)
    data = json.loads(encode_snapshot(saved))
    for spec in data["specs"]:
        spec.pop("need_manual_review", None)
    legacy_wire = json.dumps(data)
    assert all(
        s.need_manual_review is False for s in decode_snapshot(legacy_wire).specs
    )
    data["specs"][0]["need_manual_review"] = "false"
    with pytest.raises(Invalid, match="need_manual_review"):
        decode_snapshot(json.dumps(data))


@pytest.mark.asyncio
@pytest.mark.parametrize("passed", [True, False])
async def test_finished_report_waits_for_manual_review_and_replays(
    runtime, passed, monkeypatch
):
    h = runtime
    stages = h.stages.replace(
        "depends_on: []", "need_manual_review: true\n    depends_on: []"
    )
    profile = persist_profile(h, "manual-review", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "prepare a design")
    await h.engine.advance(collet.id, h.owner)
    first = h.repository.get_collet(collet.id).current().stages[0]
    artifacts = [Artifact("text", "design", ArtifactContentText("ready for review"))]
    event = ProgressEvent(E.RUN_FINISHED, first.stage_rollout_id, artifacts, [], "")
    context = ReportContext(h.owner, "execution-finished")
    result = await h.engine.report(event, context)
    after = h.repository.get_collet(collet.id)
    assert result["type"] == "RUN_FINISHED"
    assert after.current().stages[0].status is S.RUN_FINISHED
    assert after.current().stages[0].artifacts == artifacts
    assert after.current().stages[0].acceptances == []
    assert after.current().stages[1].status is S.CREATE
    assert len(h.calls) == 1
    h.evidence.verify.assert_not_awaited()
    assert await h.engine.report(event, context) == result
    assert h.repository.get_collet(collet.id).revision == after.revision

    # An in-flight/stale provider observation must not undo the review wait.
    h.state["value"] = "running"
    h.bot.get_session_runtime_status.reset_mock()
    await h.engine.advance(collet.id, h.owner)
    h.bot.get_session_runtime_status.assert_not_awaited()
    assert (
        h.repository.get_collet(collet.id).current().stages[0].status is S.RUN_FINISHED
    )
    assert len(h.calls) == 1

    # Human review of committed completion must not need the executor's lease.
    from agentclaw.community.core.task.context_collab.l5_methods import rollout_engine

    lease_until = after.records[0].lease_until
    monkeypatch.setattr(rollout_engine, "time", lambda: lease_until + 1)
    with pytest.raises(Conflict, match="allocation"):
        await h.engine.report(event, ReportContext(h.owner, "late-execution-fact"))
    bot = ActorContext(PrincipalRef("bot", "worker-a"), "product_progress")
    kind = E.ACCEPTANCE_SUCCEED if passed else E.ACCEPTANCE_FAILED
    review = ProgressEvent(
        kind,
        first.stage_rollout_id,
        artifacts,
        [AcceptanceResult("design is complete", passed, "human review")],
        "",
    )
    with pytest.raises(Conflict, match="allocation"):
        await h.engine.report(review, ReportContext(bot, "late-bot-acceptance"))
    await h.engine.report(
        review,
        ReportContext(h.owner, "human-review"),
    )
    await h.engine.advance(collet.id, h.owner)
    stored = h.repository.get_collet(collet.id)
    assert stored.current().stages[0].status.value == kind.value
    assert stored.current().stages[1].status is S.CREATE
    assert len(h.calls) == (2 if passed else 1)
    h.evidence.verify.assert_awaited_once()
    assert await h.engine.report(event, context) == result
    assert h.repository.get_collet(collet.id).revision == stored.revision


@pytest.mark.asyncio
async def test_finished_report_requires_allocation_and_executor_authority(created):
    h = created
    first = h.repository.get_collet(h.collet.id).current().stages[0]
    event = ProgressEvent(E.RUN_FINISHED, first.stage_rollout_id, [], [], "")
    with pytest.raises(Conflict, match="allocation"):
        await h.engine.report(event, ReportContext(h.owner, "not-dispatched"))
    await h.engine.advance(h.collet.id, h.owner)
    attacker = ActorContext(PrincipalRef("bot", "other-bot"), "product_progress")
    with pytest.raises(Forbidden):
        await h.engine.report(event, ReportContext(attacker, "untrusted-finished"))
    assert h.repository.get_collet(h.collet.id).current().stages[0].status is S.CREATE
    executor = ActorContext(PrincipalRef("bot", "worker-a"), "product_progress")
    await h.engine.report(event, ReportContext(executor, "allocated-executor-finished"))
    assert (
        h.repository.get_collet(h.collet.id).current().stages[0].status
        is S.RUN_FINISHED
    )
    h.evidence.verify.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["attempt", "lease", "delivery", "stop"])
async def test_waiting_manual_review_cannot_revive_revoked_execution(
    runtime, revocation
):
    h = runtime
    stages = h.stages.replace(
        "depends_on: []", "need_manual_review: true\n    depends_on: []"
    )
    profile = persist_profile(h, "revoked-review", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "prepare a design")
    await h.engine.advance(collet.id, h.owner)
    first = h.repository.get_collet(collet.id).current().stages[0]
    await h.engine.report(
        ProgressEvent(E.RUN_FINISHED, first.stage_rollout_id, [], [], ""),
        ReportContext(h.owner, "finished-before-revocation"),
    )
    saved = h.repository.get_collet(collet.id)
    if revocation == "stop":
        saved.stopped = True
    elif revocation == "attempt":
        saved.records[0].attempt = ""
    elif revocation == "lease":
        saved.records[0].lease_until = 0
    else:
        saved.records[0].dispatch_state = "revoked"
    h.repository.save(saved, saved.revision)
    with pytest.raises(Conflict):
        await h.engine.report(
            ProgressEvent(E.ACCEPTANCE_SUCCEED, first.stage_rollout_id, [], [], ""),
            ReportContext(h.owner, "review-after-revocation"),
        )
    assert (
        h.repository.get_collet(collet.id).current().stages[0].status is S.RUN_FINISHED
    )
    assert len(h.calls) == 1
    h.evidence.verify.assert_not_awaited()


def test_finished_report_cannot_claim_acceptance_results():
    with pytest.raises(Invalid, match="RUN_FINISHED"):
        ProgressEvent.from_dict(
            {
                "type": "RUN_FINISHED",
                "stage_rollout_id": 1,
                "artifacts": [],
                "acceptances": [
                    {"condition": "done", "passed": True, "reason": "self checked"}
                ],
                "error_msg": "",
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("need_manual_review", [True, False])
async def test_product_review_gate_is_independent_of_completion_policy(
    runtime, need_manual_review
):
    h = runtime
    stages = h.stages.replace(
        "depends_on: []",
        f"need_manual_review: {str(need_manual_review).lower()}\n"
        "    review_required: true\n    depends_on: []",
    )
    profile = persist_profile(h, "independent-review-policies", h.composition, stages)
    collet = await h.service.create_product_collet(profile.id, "prepare a design")
    await h.engine.advance(collet.id, h.owner)
    first = h.repository.get_collet(collet.id).current().stages[0]
    if need_manual_review:
        await h.engine.report(
            ProgressEvent(E.RUN_FINISHED, first.stage_rollout_id, [], [], ""),
            ReportContext(h.owner, "execution-completed"),
        )
        assert (
            h.repository.get_collet(collet.id).current().stages[0].status
            is S.RUN_FINISHED
        )
        assert len(h.calls) == 1
    await h.engine.report(
        ProgressEvent(E.ACCEPTANCE_SUCCEED, first.stage_rollout_id, [], [], ""),
        ReportContext(h.owner, "acceptance-completed"),
    )
    await h.engine.advance(collet.id, h.owner)
    current = h.repository.get_collet(collet.id).current()
    assert current.stages[0].status is S.REVIEWING
    assert current.stages[1].status is S.CREATE
    assert len(h.calls) == 1

    await h.service.approve_stage_review(
        first.stage_rollout_id, "product-review-approved"
    )
    assert (
        h.repository.get_collet(collet.id).current().stages[0].status
        is S.ACCEPTANCE_SUCCEED
    )
    await h.engine.advance(collet.id, h.owner)
    assert len(h.calls) == 2
