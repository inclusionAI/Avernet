"""One judge response, one candidate projection, no answer key or gate in the feedback."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentclaw.community.core.evolution_runs.control.bot_feedback import _project
from agentclaw.community.core.evolution_runs.control.bot_judge import ConversationJudge
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.rounds import stop_reason

RULE = {"kind": "llm_judge", "model": "local", "rubric": "clarity", "pass_score": 7}
DIAGNOSIS = {
    "category": "context_retention",
    "root_cause": "Confused two constraints",
    "evidence": "The second answer ignores a constraint",
    "suggestion": "Check constraints on follow-up",
    "confidence": "medium",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        None,
        {},
        "invalid",
        {"confidence": "high"},
        DIAGNOSIS | {"evidence": "private reference"},
        DIAGNOSIS | {"suggestion": "see https://example.invalid"},
        DIAGNOSIS | {"root_cause": "private answer"},
    ],
)
async def test_optional_diagnosis_never_changes_or_retries_a_score(extra):
    complete = AsyncMock(
        return_value=json.dumps(
            {"score": 3, "reason": "private reference", "diagnosis": extra}
        )
    )
    judge = ConversationJudge(RULE, complete)
    case = SimpleNamespace(
        turns=["private prompt"], metadata={"reference": ["private reference"]}
    )
    result = await judge.grade(
        case, [{"content": "private prompt"}, {"content": "private answer"}]
    )
    assert result == {
        "score": 3,
        "reason": "Judge explanation withheld.",
        "attempts": 1,
    }
    complete.assert_awaited_once()
    info, model = _project({}, {"passed": False, "grade": result}, RULE)
    assert info["reason_code"] == "BELOW_THRESHOLD" and model is None


def test_mismatched_outcome_and_missing_scores():
    with pytest.raises(Rejected):
        _project({}, {"passed": True, "grade": {"score": 2}}, RULE)
    with pytest.raises(Rejected):
        _project(
            {"keywords": ["private"]},
            {"passed": False, "matches": [True]},
            {"kind": "keywords"},
        )
    assert _project({}, {"passed": None}, RULE) == ({"reason_code": "UNSCORED"}, None)


@pytest.mark.parametrize(
    "verdict,outcomes,reason",
    [
        ("PASS", [True, False], None),
        ("FAIL", [False], None),
        ("BLOCKED", [None, False], "gate_blocked"),
        ("NEEDS_PAIRED_CONFIRMATION", [False], "gate_needs_paired_confirmation"),
        ("PASS", [None], "incomplete_evaluation"),
        ("PASS", [True], "all_passed"),
    ],
)
def test_bot_stop_conditions(verdict, outcomes, reason):
    payload = {
        "round_index": 1,
        "spec": {"max_rounds": 3},
        "gate": {"verdict": verdict},
        "bot_eval_pair": {"candidate": {"cases": [{"passed": v} for v in outcomes]}},
    }
    assert stop_reason(payload) == reason


@pytest.mark.parametrize("size", [240, 241, 512])
def test_judge_reason_fits_feedback_without_losing_the_observation(size):
    reason = ("Missed a constraint. " * 26)[: size - 1] + "."
    grade = {"score": 4, "reason": reason}
    info, model = _project({}, {"passed": False, "grade": grade}, RULE)
    assert model is None
    expected = reason if size <= 240 else reason[:239].rstrip() + "…"
    assert info["reason"] == expected
    assert grade["reason"] == reason


@pytest.mark.parametrize("suffix", ["token", "https://example.invalid", "baseline"])
def test_judge_reason_is_screened_before_shortening(suffix):
    reason = "The follow-up missed a constraint. " * 8 + suffix
    grade = {"score": 4, "reason": reason}
    info, model = _project({}, {"passed": False, "grade": grade}, RULE)
    assert model is None
    assert info["reason"] == "Conversation score 4/10 below threshold 7/10."


@pytest.mark.asyncio
@pytest.mark.parametrize("referenced", [True, False])
async def test_reference_fragments_never_cross_the_judge_boundary(referenced):
    reference = ["The capital is Paris."] if referenced else []
    reason = "Should have answered Paris"
    finding = DIAGNOSIS | {
        "category": "factual_accuracy",
        "root_cause": "Missed Paris",
        "evidence": "Did not say Paris",
        "suggestion": "Try Paris",
    }
    complete = AsyncMock(
        return_value=json.dumps({"score": 3, "reason": reason, "diagnosis": finding})
    )
    case = SimpleNamespace(turns=["Question"], metadata={"reference": reference})
    grade = await ConversationJudge(RULE, complete).grade(
        case, [{"content": "Question"}, {"content": "Unknown"}]
    )
    complete.assert_awaited_once()
    assert grade["score"] == 3 and grade["attempts"] == 1
    info, model = _project(
        {"reference": reference}, {"passed": False, "grade": grade}, RULE
    )
    if referenced:
        assert "Paris" not in json.dumps(grade)
        assert info["reason"] == "Conversation score 3/10 below threshold 7/10."
        assert info["diagnosis"] == {
            "kind": "FACTUAL_ACCURACY",
            "basis": info["reason"],
        }
        assert model is None
    else:
        assert info["reason"] == reason
        assert model["next_check"] == "Try Paris"
