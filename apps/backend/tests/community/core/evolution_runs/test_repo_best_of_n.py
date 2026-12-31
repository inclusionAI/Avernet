"""Repository best-of-N must not turn a partial score or an unapproved profile into a PR."""

from copy import deepcopy

import pytest

from agentclaw.community.core.evolution_runs.control import loop_policy
from agentclaw.community.core.evolution_runs.control.rounds import stop_reason
from agentclaw.community.core.evolution_runs.control.selection import (
    selected,
    selection,
)


def chain(limit=0, profile="full"):
    rows = {}
    for index, (rid, passed) in enumerate((("a", {0, 1, 2}), ("b", {0, 2, 3, 4})), 1):
        api = {
            "mode": "strategy_and_eval",
            "request": {
                "evaluation": {"profile_ref": profile},
                "target": {"kind": "repo"},
            },
            "evaluation_total": 5,
            "approval_profile": "full",
            "loop_policy": loop_policy.merge(
                loop_policy.REPO_LIMITS,
                {"budget": {"max_rounds": 2}, "delivery": {"max_regressions": limit}},
            ),
        }
        previous = "a" if index == 2 else None
        p = {
            "spec": {"api": api, "max_rounds": 2, "conditions_sha256": "same"},
            "loop_key": "root",
            "loop_root_run_id": "a",
            "round_index": index,
            "prior_evaluation_run_id": previous,
            "parent_run_id": previous,
            "loop_status": "continued_next_round"
            if index == 1
            else "stopped:max_rounds_reached",
            "next_round_run_id": "b" if index == 1 else None,
            "repo_patches": [{"repo": "project", "unified_diff": rid}],
            "gate": {"verdict": "PASS"},
            "feedback": {"evaluation_id": rid, "sha256": "archive"},
            "comparison": {
                "conditions_sha256": "same",
                "comparable": True,
                "scope_mode": "full",
                "comparison_mode": "paired",
                "scheduled": 5,
                "scored": 5,
                "policy_violations": 0,
                "unknown_count": 0,
            },
            "final_cases": [
                {"case_id": str(i), "baseline": i < 2, "candidate": i in passed}
                for i in range(5)
            ],
        }
        rows[rid] = {"id": rid, "scope": "repo", "state": "completed", "payload": p}
    return rows


@pytest.mark.parametrize(
    "limit,gate,winner", [(0, "PASS", "a"), (1, "PASS", "b"), (1, "FAIL", "a")]
)
def test_regression_threshold_never_overrides_gate(limit, gate, winner):
    rows = chain(limit)
    rows["b"]["payload"]["gate"]["verdict"] = gate
    before = deepcopy(rows)
    result = selection(rows["b"], rows.get)
    assert selected(result, winner)
    assert result["delivery_decision"]["regressions"] == (winner == "b")
    assert before == rows


def test_smoke_and_changed_conditions_cannot_authorize_review():
    rows = chain(1, "smoke")
    choice = selection(rows["a"], rows.get)
    assert not selected(choice, "b")
    assert choice["delivery_decision"]["reason"] == "full_evaluation_required"
    rows["b"]["payload"]["spec"]["api"]["loop_policy"]["delivery"][
        "min_passed_gain"
    ] = 3
    assert not selection(rows["a"], rows.get)["selection_final"]


def test_previous_baseline_and_live_pair_must_both_improve():
    rows = chain(1)
    for case in rows["b"]["payload"]["final_cases"]:
        case["baseline"] = case["candidate"]
    assert selected(selection(rows["a"], rows.get), "a")
    rows["b"]["payload"]["final_cases"][0]["case_id"] = "different"
    assert selected(selection(rows["b"], rows.get), "a")


def test_repo_all_passed_policy_and_hard_budget():
    rows = chain()
    p = rows["a"]["payload"]
    for case in p["final_cases"]:
        case["candidate"] = True
    assert stop_reason(p) == "all_passed"
    p["spec"]["api"]["loop_policy"]["early_stop"]["stop_on_all_passed"] = False
    assert stop_reason(p) is None
    p["round_index"] = 2
    assert stop_reason(p) == "max_rounds_reached"
