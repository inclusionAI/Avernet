"""Relay completion ordering, evidence scope and terminal-state upgrade guards."""

from copy import deepcopy
import json

import pytest

from agentclaw.community.core.task.context_collab.errors import (
    ContextCollabTaskConflict,
    ContextCollabTaskValidationError,
)
from agentclaw.community.core.task.context_collab.g1_secure_govern.actor_context import (
    ActorContext,
)
from agentclaw.community.core.task.context_collab.l2_agent_network.network_refs import (
    PrincipalRef,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.interpreter import (
    tick,
)
from agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.program import (
    digest,
)
from .fixtures import options
from .host_fixtures import production as production, upload, report
from .test_production_host import create, active


@pytest.mark.asyncio
async def test_finish_cannot_reference_prior_task_artifacts(production):
    h = production
    c = await create(
        h, options("relay_distributed", {"max_rollout_num": 1, "max_stages": 2})
    )
    first = active(h, c)
    first_bot = next(iter(first["members"]))
    old_artifact = await upload(h, c, first, first_bot)
    await report(
        h,
        c,
        first,
        first_bot,
        "propose_next",
        {
            "mode": "single",
            "participants": ["bot-b"],
            "objective": "next",
            "acceptance": ["verified"],
        },
        "next",
    )
    await report(
        h,
        c,
        first,
        first_bot,
        "report_final",
        {"artifacts": [old_artifact]},
        "first-final",
    )
    await h.dsl.worker.drive(c.id, h.actor)
    second = active(h, c)
    bot = next(iter(second["members"]))
    artifact = await upload(h, c, second, bot, request="second-artifact")
    with pytest.raises(
        ContextCollabTaskValidationError, match="artifact_not_in_finish_scope"
    ):
        await report(
            h,
            c,
            second,
            bot,
            "propose_finish",
            {"evidence_refs": [old_artifact["artifact_id"], artifact["artifact_id"]]},
            "mixed-finish",
        )
    assert h.storage.read(c.id, h.actor).tasks[second["task_id"]]["proposal"] is None
    await report(
        h,
        c,
        second,
        bot,
        "propose_finish",
        {"evidence_refs": [artifact["artifact_id"]]},
        "finish",
    )
    await report(
        h, c, second, bot, "report_final", {"artifacts": [artifact]}, "second-final"
    )
    await h.dsl.worker.drive(c.id, h.actor)
    assert h.storage.read(c.id, h.actor).collet["status"] == "SUCCEEDED"


@pytest.mark.asyncio
async def test_historical_failed_root_rejects_new_finish_but_replays_receipt(
    production,
):
    h = production
    c = await create(
        h, options("relay_distributed", {"max_rollout_num": 1, "max_stages": 1})
    )
    d = active(h, c)
    bot = next(iter(d["members"]))
    artifact = await upload(h, c, d, bot)
    final_payload = {"artifacts": [artifact]}
    actor = ActorContext(PrincipalRef("bot", bot), "dsl_task_ingress")

    def old_version_completion(state):
        # Pre-upgrade report_final did not require a decision. Seed its durable
        # facts to verify that new commands cannot revive the failed chain.
        task = state.tasks[d["task_id"]]
        dispatch = state.dispatches[d["dispatch_id"]]
        stage = next(s for s in state.stages if s["id"] == task["stage_id"])
        task["status"] = dispatch["status"] = stage["status"] = "SUCCEEDED"
        task["artifacts"] = stage["artifacts"] = deepcopy([artifact])
        task["accepted_dispatch_id"] = d["dispatch_id"]
        task["revision"] += 1
        state.receipts[digest([actor.actor.to_dict(), "command", "old-final"])] = {
            "fingerprint": digest(
                [d["task_id"], d["dispatch_id"], "report_final", final_payload]
            ),
            "result": {"accepted": True, "status": "SUCCEEDED"},
        }
        tick(state)

    h.storage.mutate(c.id, h.actor, "report", old_version_completion)
    before = h.storage.read(c.id, h.actor)
    assert before.collet["status"] == "FAILED"
    assert before.stages[0]["status"] == "SUCCEEDED"
    assert before.heads()[0]["error_msg"] == "relay_finish_missing_at_stage_limit"
    from agentclaw.community.core.task.context_collab.l6_products.persistence.product_relational_models import (
        EventRow,
    )

    with h.storage.transaction() as session:
        audits = (
            h.storage.query(session, EventRow)
            .filter_by(event_kind="collaboration_dsl.rollout_failed")
            .all()
        )
        assert len(audits) == 1
        assert json.loads(audits[0].payload) == {
            "kind": "rollout_failed",
            "rollout_id": before.heads()[0]["id"],
            "reason": "relay_finish_missing_at_stage_limit",
        }
    with pytest.raises(ContextCollabTaskConflict, match="execution_already_terminal"):
        await report(
            h,
            c,
            d,
            bot,
            "propose_finish",
            {"evidence_refs": [artifact["artifact_id"]]},
            "late-finish",
        )
    after = h.storage.read(c.id, h.actor)
    assert (after.collet, after.receipts, after.tasks) == (
        before.collet,
        before.receipts,
        before.tasks,
    )
    assert await report(h, c, d, bot, "report_final", final_payload, "old-final") == {
        "accepted": True,
        "status": "SUCCEEDED",
    }
    context = await report(h, c, d, bot, "read_dependencies", {}, "read-failed")
    assert (
        context["task_context"]["collet_rollout"]["error_msg"]
        == "relay_finish_missing_at_stage_limit"
    )
    assert context["task_context"]["root_collet_rollout"]["status"] == "FAILED"


@pytest.mark.asyncio
async def test_expired_execution_cannot_accept_new_decision(production, monkeypatch):
    h = production
    c = await create(h, options("relay_distributed", {"max_rollout_num": 1}))
    d = active(h, c)
    bot = next(iter(d["members"]))
    artifact = await upload(h, c, d, bot)
    before = h.storage.read(c.id, h.actor)
    with monkeypatch.context() as patch:
        patch.setattr(
            "agentclaw.community.core.task.context_collab.l6_products.collaboration_runtime.task_validation.time.time",
            lambda: before.snapshot["deadline"] + 1,
        )
        with pytest.raises(
            ContextCollabTaskConflict, match="execution_already_terminal"
        ):
            await report(
                h,
                c,
                d,
                bot,
                "propose_finish",
                {"evidence_refs": [artifact["artifact_id"]]},
                "expired-finish",
            )
        h.storage.mutate(c.id, h.actor, "dispatch", tick)
    after = h.storage.read(c.id, h.actor)
    assert after.collet["status"] == "FAILED"
    assert after.heads()[0]["error_msg"] == "deadline_exhausted"
    assert after.tasks[d["task_id"]]["proposal"] is None


@pytest.mark.asyncio
async def test_terminal_fence_is_rechecked_after_verification_io(production):
    h = production
    c = await create(h, options("relay_distributed", {"max_rollout_num": 1}))
    d = active(h, c)
    bot = next(iter(d["members"]))
    artifact = await upload(h, c, d, bot)
    original_host = h.host

    class ConcurrentFailureHost:
        async def execute(self, kind, operation_id, payload, actor):
            result = await original_host.execute(kind, operation_id, payload, actor)
            if kind == "verify" and payload["event"] == "propose_finish":

                def fail_root(state):
                    record = state.invocations[f"{state.heads()[0]['id']}:root"]
                    record["status"] = "FAILED"
                    record["error_msg"] = "host_operation_retry_exhausted"
                    tick(state)

                h.storage.mutate(c.id, h.actor, "dispatch", fail_root)
            return result

    # This dependency interleaves a real committed failure between the read
    # preflight and the command's commit, without mocking either state check.
    h.dsl.host = ConcurrentFailureHost()
    with pytest.raises(ContextCollabTaskConflict, match="execution_already_terminal"):
        await report(
            h,
            c,
            d,
            bot,
            "propose_finish",
            {"evidence_refs": [artifact["artifact_id"]]},
            "racing-finish",
        )
    state = h.storage.read(c.id, h.actor)
    assert state.collet["status"] == "FAILED"
    assert state.tasks[d["task_id"]]["proposal"] is None
    assert not state.receipts


@pytest.mark.asyncio
async def test_finish_rejection_logs_safe_reason_not_evidence_text(production, caplog):
    h = production
    c = await create(h, options("relay_distributed", {"max_rollout_num": 1}))
    d = active(h, c)
    bot = next(iter(d["members"]))
    with caplog.at_level("ERROR"), pytest.raises(ContextCollabTaskValidationError):
        await report(
            h,
            c,
            d,
            bot,
            "propose_finish",
            {"evidence_refs": ["private-evidence-sentinel-never-log"]},
            "invalid-finish",
        )
    assert "error_reason=invalid_artifact_id" in caplog.text
    assert d["task_id"] in caplog.text
    assert "private-evidence-sentinel-never-log" not in caplog.text
