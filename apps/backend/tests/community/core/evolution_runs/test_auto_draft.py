"""The dispatcher must pass the same authorization and editor checks as an owner."""

from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from agentclaw.community.core.evolution_runs.control import auto_draft, views
from agentclaw.community.core.evolution_runs.control.objects import digest
from agentclaw.community.core.evolution_runs.control.protocols import Actor, Rejected
from agentclaw.community.core.evolution_runs.protocols import RunConflict

from .test_draft_editor import case as case
from .test_mounted_http import api as api


@pytest.fixture
def delivery(api, case):
    service = api.service
    api.caller.user_id = "owner"
    service.cfg = replace(api.policy, operators=frozenset({"owner"}))
    api.bots.resolve.return_value = case.bot
    api.bots.registry.get.return_value = case.registry
    service.draft_queue = lambda: case.queue
    case.worker.service = lambda: service
    api.storage.update(case.store)
    ctx = service.context(Actor(service.tenant, "owner"))
    for key, value in case.objects.items():
        ctx.objects.write(key, value)
    case.spec["operator"] = "owner"
    case.spec["api"].update(
        ctx.ownership,
        mode="strategy_and_eval",
        bot_policy={"delivery": {"auto_apply_best_to_draft": True}},
    )
    case.spec["api"]["request"].update(
        delivery={"auto_apply_best_to_draft": True}, target={"kind": "bot"}
    )
    case.p.pop("review")
    row = api.journal["run"] = case.row | {"scope": service.cfg.scopes["bot"]}
    api.journal.record_delivery = case.save
    api.journal.record_review = lambda row, doc: row["payload"].setdefault(
        "review", doc
    )
    return NS(ctx=ctx, service=service, row=row, case=case, api=api)


def projection(d):
    return views._enrich(d.ctx, d.row, None, {"stage": "completed"}).get("auto_draft")


@pytest.mark.parametrize(
    "fault",
    [
        "ok",
        "lock",
        "draft",
        "gate",
        "cancel",
        "missing",
        "user_review",
        "disabled",
        "handoff",
        "no_evaluation",
    ],
)
def test_opt_in(delivery, fault):
    d = delivery
    case = d.case
    if fault == "disabled":
        case.spec["api"]["bot_policy"]["delivery"]["auto_apply_best_to_draft"] = False
    elif fault == "gate":
        case.p["gate"]["verdict"] = "FAIL"
    elif fault == "missing":
        case.p["comparison"]["scored"] = 0
    elif fault == "user_review":
        case.p["review"] = {"decision": "reject", "reason": "rejected"}
    elif fault == "cancel":
        d.api.storage["rsi/runs/run/cancel.json"] = b"{}"
    elif fault == "handoff":
        d.api.bots.resolve.side_effect = PermissionError("private")
    elif fault == "no_evaluation":
        case.p.pop("bot_eval_pair")
        assert projection(d) == {"status": "held", "reason": "no_evaluation"}
        return
    if fault != "disabled":
        assert projection(d) == {"status": "pending"}
    for _ in range(2):
        auto_draft.settle(d.service, d.row)
    assert d.service.cache().acquire_lock_strict.call_args.args == (
        "rsi:control:" + digest(d.ctx.objects.root.encode()),
    )
    if fault in ("gate", "missing", "disabled", "user_review", "cancel", "handoff"):
        if fault == "disabled":
            assert projection(d) is None
        else:
            assert projection(d)["status"] == "held"
        if fault == "handoff":
            assert projection(d)["reason"] == "access_denied"
        case.queue.enqueue.assert_not_called()
        case.registry.move_ref.assert_not_called()
        return
    case.queue.enqueue.assert_called_once()
    assert projection(d) == {"status": "submitted", "winner_run_id": "run"}
    if fault == "lock":
        case.edit_locks.get_lock.return_value = NS(
            is_owner=True,
            can_edit=True,
            need_lock=True,
            lock=NS(holder_user_id="other"),
        )
    if fault == "draft":
        case.data["notes.md"] = b"user"
    case.worker.handle(case.queue.enqueue.call_args.args[1])
    result = d.api.request("GET", "/runs/run/delivery")
    if fault == "ok":
        assert result["status"] == "draft" and result["delivery"]["editor_verified"]
        assert case.refs["draft"] == case.candidate
    else:
        assert result["status"] == "failed"
        case.registry.move_ref.assert_not_called()
        case.identity.update_bot_file.assert_not_called()
        case.skills.upload_local_skill.assert_not_called()
        case.resources.upload_file.assert_not_called()
    assert case.refs["active"] == case.base


def test_earlier_winner_only_after_completed_chain(delivery):
    d = delivery
    p = d.row["payload"]
    p["spec"]["max_rounds"] = 2
    p.update(
        round_index=1,
        loop_key="loop",
        loop_status="continued_next_round",
        next_round_run_id="two",
        feedback={"evaluation_id": "run", "sha256": "stored"},
    )
    p["bot_eval_pair"]["candidate"]["cases"] = [{"passed": True}]
    final = d.api.journal["two"] = deepcopy(d.row) | {"id": "two"}
    end = final["payload"]
    end.pop("next_round_run_id")
    end.update(
        round_index=2,
        parent_run_id="run",
        prior_evaluation_run_id="run",
        loop_root_run_id="run",
        loop_status="stopped:max_rounds_reached",
        feedback={"evaluation_id": "two", "sha256": "other"},
    )
    end["bot_eval_pair"]["candidate"]["cases"] = [{"passed": False}]
    auto_draft.settle(d.service, d.row)
    d.case.queue.enqueue.assert_not_called()
    auto_draft.settle(d.service, final)
    assert d.case.queue.enqueue.call_args.args[1]["run_id"] == "run"
    assert "review" not in end


@pytest.mark.parametrize("failure", ["busy", "conflict", "queue"])
def test_reconcile_transient_errors_under_owner_lock(delivery, failure):
    d = delivery
    if failure == "busy":
        d.service.cache().acquire_lock_strict.side_effect = [None, "token"]
    elif failure == "conflict":
        d.api.bots.resolve.side_effect = [RunConflict(), d.case.bot]
    else:
        d.case.queue.enqueue.side_effect = [TimeoutError(), None]
    with pytest.raises(Rejected):
        auto_draft.settle(d.service, d.row)
    assert projection(d) == {"status": "pending"}
    d.api.bots.resolve.side_effect = None
    auto_draft.settle(d.service, d.row)
    assert projection(d)["status"] == "submitted"
    if failure == "queue":
        a, b = d.case.queue.enqueue.call_args_list
        assert a == b


def test_concurrent_reconciler_cannot_replace_first_receipt(delivery, monkeypatch):
    d = delivery
    winning = {"status": "submitted", "winner_run_id": "run"}

    def raced(ctx, final):
        ctx.objects.write("auto-draft/run", winning, immutable=True)
        return {"status": "held", "reason": "late"}

    monkeypatch.setattr(auto_draft, "_apply", raced)
    auto_draft.settle(d.service, d.row)
    assert projection(d) == winning
