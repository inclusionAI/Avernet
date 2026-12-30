"""Decision evidence for automatic Bot runs, including exact threshold boundaries."""

import pytest

from agentclaw.community.core.evolution_runs.control import auto_draft, loop_gain
from agentclaw.community.core.evolution_runs.control.rounds import stop_reason
from agentclaw.community.core.evolution_runs.control.selection import (
    selected,
    selection,
)

from .test_auto_draft import api as api, case as case, delivery as delivery
from .test_loop_selection import chain


def policy():
    return {
        "early_stop": {"consecutive_no_change": 2, "stop_on_all_passed": True},
        "delivery": {"min_judge_gain": 0.5, "auto_apply_best_to_draft": True},
    }


def cases(scores):
    return [
        {"case_id": str(i), "passed": g >= 7, "grade": {"score": g}}
        for i, g in enumerate(scores)
    ]


def judged(before, after):
    rows = chain()
    for row, base, candidate in zip(rows.values(), before, after, strict=True):
        p = row["payload"]
        p["spec"]["api"]["bot_policy"] = policy()
        p["comparison"]["comparison_mode"] = "paired"
        pair = p["bot_eval_pair"]
        pair["parent"] = {"cases": cases(base)}
        pair["candidate"]["cases"] = cases(candidate)
    return rows


@pytest.mark.parametrize(
    "candidate,reason,allowed",
    [
        ((8, 6), "no_gain", False),
        ((9, 6), "judge_gain", True),
        ((7, 7), "more_passed", True),
        ((8, 5), "judge_declined", False),
        ((6, 6), "fewer_passed", False),
    ],
)
def test_gain_is_required_even_with_a_clean_gate(candidate, reason, allowed):
    rows = judged([(8, 6)] * 3, [candidate] * 3)
    result = selection(rows["b"], rows.get)
    assert result["delivery_decision"]["reason"] == reason
    assert selected(result, "a") is allowed
    assert result["best_candidate"]["round"] == 1


def test_frozen_and_live_baselines_both_matter():
    rows = judged([(9, 6), (4, 4), (10, 6)], [(10, 6), (7, 7), (8, 7)])
    # B passes more cases but scores below the first baseline. C improves
    # over the reference but scores below its own paired baseline.
    choice = selection(rows["c"], rows.get)
    assert selected(choice, "a")
    assert choice["delivery_decision"]["reason"] == "judge_gain"
    rows["a"]["payload"]["gate"]["verdict"] = "FAIL"
    decision = selection(rows["c"], rows.get)["delivery_decision"]
    assert decision["reason"] == "judge_declined" and not decision["eligible"]
    assert decision["compared_with"] == "paired_baseline"
    assert (
        decision["baseline"]["round"] == 1 and decision["paired_baseline"]["round"] == 3
    )


def test_threshold_and_stable_ties():
    ref = {"passed": 10, "judge_mean": 8.2}
    score = dict(ref, run_id="x", round=1, gate="PASS", judge_mean=8.7, total=10)
    assert loop_gain.compare(score, ref, ref, 0.5)["eligible"]
    assert loop_gain.compare(score, ref, ref, 0.51)["reason"] == "below_min_judge_gain"


def test_incomplete_parent_and_gate_failure_cannot_qualify():
    rows = judged([(4, 4)] * 3, [(9, 9)] * 3)
    for row in rows.values():
        row["payload"]["gate"]["verdict"] = "FAIL"
    choice = selection(rows["b"], rows.get)
    assert choice["delivery_decision"]["reason"] == "gate_not_passed"
    assert not selected(choice, "a")
    for row in rows.values():
        row["payload"]["bot_eval_pair"]["parent"]["cases"][0]["passed"] = None
    assert (
        selection(rows["c"], rows.get)["delivery_decision"]["reason"]
        == "incomplete_evaluation"
    )


def test_all_passed_switch_and_untrusted_successor():
    rows = judged([(4, 4)] * 3, [(9, 9)] * 3)
    first = rows["a"]["payload"]
    assert stop_reason(first) == "all_passed"
    first["spec"]["api"]["bot_policy"]["early_stop"]["stop_on_all_passed"] = False
    assert stop_reason(first) is None
    assert not selection(rows["c"], rows.get)["selection_final"]


@pytest.mark.parametrize("improved", [False, True])
def test_single_round_no_gain_cannot_enter_draft_queue(delivery, improved):
    d = delivery
    p = d.row["payload"]
    p["spec"].update(max_rounds=1)
    p["spec"]["api"]["bot_policy"] = policy()
    p.update(
        round_index=1,
        loop_key="run",
        feedback={"evaluation_id": "run", "sha256": "stored"},
    )
    pair = p["bot_eval_pair"]
    pair["parent"]["cases"] = [{"case_id": "0", "passed": not improved}]
    pair["candidate"]["cases"] = [{"case_id": "0", "passed": True}]
    auto_draft.settle(d.service, d.row)
    receipt = d.ctx.objects.read("auto-draft/run", True)
    if improved:
        d.case.queue.enqueue.assert_called_once()
        assert receipt == {"status": "submitted", "winner_run_id": "run"}
    else:
        d.case.queue.enqueue.assert_not_called()
        assert "review" not in p
        assert receipt == {"status": "held", "reason": "no_gain"}


def test_pass_then_no_change_writes_only_the_winning_draft(delivery):
    from copy import deepcopy
    from agentclaw.community.core.evolution_runs.control.objects import digest, encode

    d = delivery
    p = d.row["payload"]
    p["spec"].update(max_rounds=2)
    p["spec"]["api"]["bot_policy"] = policy()
    p.update(
        loop_key="bot-loop",
        round_index=1,
        next_round_run_id="two",
        loop_status="continued_next_round",
        feedback={"evaluation_id": "run", "sha256": "archived"},
    )
    pair = p["bot_eval_pair"]
    pair["parent"]["cases"] = [{"case_id": "0", "passed": False}]
    pair["candidate"]["cases"] = [{"case_id": "0", "passed": True}]
    p["spec"]["api"]["bot_policy"]["early_stop"]["stop_on_all_passed"] = False
    path = "evaluation/pair.json"
    d.api.storage["rsi/runs/run/eval/output/" + path] = encode(pair)
    p["evidence"][path] = "sha256:" + digest(encode(pair))
    end = d.api.journal["two"] = dict(
        id="two",
        state="completed",
        scope=d.row["scope"],
        payload=dict(
            spec=deepcopy(p["spec"]),
            loop_key="bot-loop",
            loop_root_run_id="run",
            round_index=2,
            parent_run_id="run",
            prior_evaluation_run_id="run",
            consecutive_no_change=1,
            loop_status="stopped:max_rounds_reached",
        ),
    )
    auto_draft.settle(d.service, end)
    d.case.queue.enqueue.assert_called_once()
    d.case.worker.handle(d.case.queue.enqueue.call_args.args[1])
    result = d.api.request("GET", "/runs/run/delivery")
    assert result["status"] == "draft" and result["delivery"]["editor_verified"]
    assert d.case.refs["draft"] == d.case.candidate
    assert d.case.refs["active"] == d.case.base


@pytest.mark.parametrize("reason", ["blocked", "no_evaluation"])
def test_unevaluated_stop_after_no_change_retains_winner(monkeypatch, reason):
    from types import SimpleNamespace as NS
    from unittest.mock import Mock

    from agentclaw.community.core.evolution_runs import mount_loop
    from agentclaw.community.core.evolution_runs.mount_driver import MountRunState
    from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
        StrategySettlement,
    )

    rows = judged([(6, 6)] * 3, [(8, 6)] * 3)
    for rid in ("b", "c"):
        p = rows[rid]["payload"]
        for key in (
            "candidate",
            "candidate_revision",
            "gate",
            "comparison",
            "feedback",
            "bot_eval_pair",
        ):
            p.pop(key)
        p["consecutive_no_change"] = 1
    row = rows["c"]
    row["state"] = "running"
    p.pop("loop_status")
    p["prior_evaluation_run_id"] = "a"
    p["mount_state"] = MountRunState(
        run_id="c", phase="strategy_running", deadline_ts=100
    ).to_dict()
    spec = NS(bot_experience=True, paired_bot_eval=True, params={})
    monkeypatch.setattr(mount_loop, "_spec_from_payload", lambda *_: spec)
    journal = Mock()
    journal.get.side_effect = lambda scope, rid: rows[rid]
    journal.move.side_effect = lambda source, state, payload: (
        source | {"state": state, "payload": payload}
    )
    driver = Mock()
    candidate = {"patch_sha256": "c"} if reason == "no_evaluation" else None
    mode = NS(blocked_reason="policy") if reason == "blocked" else None
    driver.poll_strategy.return_value = (
        MountRunState(run_id="c", phase="completed", deadline_ts=100),
        StrategySettlement(0, {}, candidate, (), mode),
    )
    rows["c"] = mount_loop.MountRunLoopService(journal)._advance_running(
        row, driver=driver, store=None, now=5
    )
    done = rows["c"]["payload"]
    assert done["loop_status"] == "stopped:" + reason
    assert done["consecutive_no_change"] == 0
    choice = selection(rows["a"], rows.get)
    assert choice == done["loop_selection"] and choice["selection_final"]
    assert choice["best_candidate"]["run_id"] == "a"
    assert choice["delivery_decision"]["reason"] == reason
    assert not selected(choice, "a")
    journal.complete_and_enqueue.assert_not_called()


def test_a_better_candidate_cannot_lose_the_judge_gain():
    rows = judged([(5, 5)] * 3, [(6, 6), (8, 6), (5, 5)])
    for row in rows.values():
        row["payload"]["spec"]["api"]["bot_policy"]["delivery"]["min_passed_gain"] = 2
    choice = selection(rows["a"], rows.get)
    assert choice["best_candidate"]["run_id"] == "b"
    assert selected(choice, "b")
    assert choice["delivery_decision"]["reason"] == "judge_gain"


@pytest.mark.parametrize(
    "passed,mean,reason,eligible",
    [
        (2, 6.5, "judge_gain", True),
        (2, 6.25, "below_min_passed_gain", False),
        (3, 6, "more_passed", True),
        (3, 5.75, "judge_declined", False),
        (0, 6.75, "fewer_passed", False),
    ],
)
def test_either_gain_can_qualify_without_regression(passed, mean, reason, eligible):
    base = {"passed": 1, "judge_mean": 6}
    score = dict(
        run_id="x", round=1, gate="PASS", passed=passed, judge_mean=mean, total=4
    )
    result = loop_gain.compare(score, base, base, 0.5, 2)
    assert result["reason"] == reason and result["eligible"] is eligible
