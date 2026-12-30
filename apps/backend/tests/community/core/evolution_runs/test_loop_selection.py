"""Ranking reads the settled chain; it cannot make an incomplete or foreign run reviewable."""

from copy import deepcopy

import pytest
from agentclaw.community.core.evolution_runs.control.selection import selection


def chain():
    rows = {}
    for i, rid in enumerate("abc", 1):
        parent = "abc"[i - 2] if i > 1 else None
        payload = {
            "spec": {
                "api": {"mode": "strategy_and_eval", "request": {}},
                "max_rounds": 3,
                "conditions_sha256": "test",
                "bot_experience": {"revision_ref": "base"},
                "bot_eval_cases": [{}, {}],
                "bot_plan": {"rule": {"kind": "llm_judge"}},
            },
            "round_index": i,
            "loop_root_run_id": "a",
            "loop_key": "same",
            "parent_run_id": parent,
            "prior_evaluation_run_id": parent,
            "next_round_run_id": "abc"[i] if i < 3 else None,
            "loop_status": "continued_next_round"
            if i < 3
            else "stopped:max_rounds_reached",
            "parent_revision": "base",
            "candidate_revision": rid,
            "candidate": {"patch_sha256": rid},
            "feedback": {"evaluation_id": rid, "sha256": "digest"},
            "gate": {"verdict": "PASS"},
            "comparison": {
                "conditions_sha256": "test",
                "comparable": True,
                "scheduled": 2,
                "scored": 2,
                "unknown_count": 0,
                "policy_violations": 0,
            },
            "bot_eval_pair": {
                "publish_id": 42,
                "version": 1,
                "candidate": {
                    "cases": [
                        {"passed": True, "grade": {"score": 8}},
                        {"passed": False, "grade": {"score": min(i, 2)}},
                    ]
                },
            },
        }
        rows[rid] = {
            "id": rid,
            "scope": "bot",
            "state": "completed",
            "payload": payload,
        }
    return rows


def test_judge_breaks_ties_then_keeps_earliest_without_mutating_history():
    rows = chain()
    original = deepcopy(rows)
    for row in rows.values():
        result = selection(row, rows.get)
        best = result["best_candidate"]
        assert result["selection_final"] and best["run_id"] == "b"
        assert best["passed"] == 1 and best["judge_mean"] == 5
    assert rows == original


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "blocked",
        "failed",
        "cancelled",
        "no_candidate",
        "missing_feedback",
        "invalid_grade",
    ],
)
def test_retain_best_when_last_round_cannot_compete(fault):
    rows = chain()
    p = rows["c"]["payload"]
    cases = p["bot_eval_pair"]["candidate"]["cases"]
    cases[1].update(passed=True, grade={"score": 10})
    if fault in ("failed", "cancelled"):
        rows["c"]["state"] = fault
    elif fault == "no_candidate":
        p.pop("candidate")
        p["loop_status"] = "stopped:no_candidate"
    elif fault == "unknown":
        p["comparison"]["unknown_count"] = 1
    elif fault == "missing_feedback":
        p.pop("feedback")
    elif fault == "invalid_grade":
        cases[0]["grade"]["score"] = True
    else:
        p["gate"]["verdict"] = "FAIL"
    choice = selection(rows["a"], rows.get)
    assert choice["best_candidate"]["run_id"] == "b"
    assert choice["selection_final"] == (fault not in ("failed", "cancelled"))


@pytest.mark.parametrize(
    "fault", ["missing", "target", "loop", "condition", "release", "cycle", "parent"]
)
def test_no_winner_for_broken_or_unrelated_chain(fault):
    rows = chain()
    p = rows["b"]["payload"]
    if fault == "missing":
        rows.pop("b")
    elif fault == "target":
        p["spec"]["bot_experience"]["revision_ref"] = "other"
    elif fault == "condition":
        p["spec"]["conditions_sha256"] = "another"
    elif fault == "release":
        p["bot_eval_pair"]["version"] = 2
    elif fault == "cycle":
        p["next_round_run_id"] = "a"
    elif fault == "parent":
        p["parent_run_id"] = "c"
    else:
        p["loop_key"] = "unrelated"
    assert selection(rows["a"], rows.get) == {
        "best_candidate": None,
        "selection_final": False,
    }
