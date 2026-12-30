import json

import pytest
from agentclaw.community.core.evolution_runs.control.feedback import documents
from agentclaw.community.core.evolution_runs.control.objects import encode
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.root_causes import MAX_BRIEF_BYTES


def test_bounded_grouped_analysis_and_case_drill_down():
    rows = [dict(case_id=f"q{i}", attempt=1, candidate=False) for i in range(55)]
    rows += [
        dict(case_id="timeout", attempt=2, candidate=None),
        dict(case_id="pass", attempt=1, candidate=True),
    ]
    diagnostics = {
        r["case_id"]: dict(
            attempt=1, outcome=False, root_cause="同类问题" * 40 + str(i // 4)
        )
        for i, r in enumerate(rows[:50])
    }
    diagnostics["timeout"] = dict(
        attempt=2,
        outcome=None,
        reason_code="TIMEOUT",
        failure_stage="COLLECTING_CANDIDATE",
    )
    diagnostics["q50"] = dict(
        attempt=1,
        outcome=False,
        reason_code="FAIL_TEST",
        signals={"post_edit_validation": "UNKNOWN"},
        failed_tests=[dict(status="MISSING", group="fail_to_pass", test_id="missing")],
    )
    doc = documents({}, rows, dict(diagnostics=diagnostics))
    brief = doc["root_causes"]
    assert brief["counts"] == {"reported": 50, "hypothesis": 0, "unknown": 6}
    assert len(encode(brief)) <= MAX_BRIEF_BYTES
    assert brief["groups"][0]["count"] == 4 and brief["omitted_cases"] > 0
    assert json.loads(doc["documents"]["root-causes.json"]) == brief
    assert doc["cases"][50]["analysis"]["category"] == "MISSING_TESTS"
    assert (
        doc["cases"][-2]["outcome"] == "unscored"
        and doc["cases"][-2]["root_cause"] is None
    )
    assert "COLLECTING_CANDIDATE" in doc["cases"][-2]["reason"]
    assert "document" not in doc["cases"][-1]
    assert len(doc["cases"]) == 57
    with pytest.raises(Rejected):
        documents({}, rows, dict(diagnostics={"wrong": {}}))


def test_analysis_only_uses_candidate_evidence():
    rows = [dict(case_id="q", attempt=1, candidate=False)]
    info = dict(
        attempt=1,
        outcome=False,
        reason_code="FAIL_TEST",
        root_cause="baseline environment error",
        diagnosis={"basis": "baseline timeout"},
        reason="https://private.invalid",
        failed_tests=[
            dict(status="FAIL", group="pass_to_pass", test_id="test_case::test_a")
        ],
    )
    record = documents({}, rows, dict(diagnostics={"q": info}))
    assert record == documents(
        {}, [rows[0] | {"baseline": True}], dict(diagnostics={"q": info}, gate="FAIL")
    )
    case = record["cases"][0]
    assert case["analysis"]["status"] == "hypothesis" and case["root_cause"] is None
    assert (
        "baseline" not in encode(record).decode()
        and "private" not in encode(record).decode()
    )


@pytest.mark.parametrize(
    "patch",
    [
        {"outcome": True},
        {"attempt": False},
        {"reason_code": "PASS"},
        {"failed_test_count": 1},
    ],
)
def test_contradictory_diagnosis_rejected(patch):
    with pytest.raises(Rejected):
        documents(
            {},
            [dict(case_id="q", attempt=1, candidate=False)],
            {"diagnostics": {"q": {"outcome": False, "attempt": 1} | patch}},
        )


def test_feedback_budget_removes_duplicate_documents_before_case_data(monkeypatch):
    from copy import deepcopy
    from agentclaw.community.core.evolution_runs.control import feedback

    rows = [dict(case_id=f"q{i}", attempt=1, candidate=False) for i in range(40)]
    doc = documents({}, rows, {})
    original = encode(doc)

    def archive(budget):
        monkeypatch.setattr(feedback, "MAX_BYTES", budget)
        raw = feedback._archive_bytes(deepcopy(doc))
        assert len(raw) <= budget
        return json.loads(raw)

    assert archive(len(original)) == doc
    first = archive(len(original) - 1)
    assert first["cases"] == doc["cases"]
    assert first["summary"]["omitted_case_documents"] == 0
    assert "## q0" not in first["documents"]["report.md"]
    assert "## q0" in first["documents"]["cases/1.md"]
    second = archive(len(encode(first)) - 1)
    assert second["summary"]["omitted_case_documents"] == len(rows)
    assert second["summary"]["omitted_cases"] == 0
    assert not any("document" in case for case in second["cases"])
    assert json.loads(second["documents"]["cases.json"]) == second["cases"]
    third = archive(len(encode(second)) - 1)
    assert third["cases"] == second["cases"]
    assert "cases.json" not in third["documents"]
    small = archive(4000)
    assert 0 < len(small["cases"]) < len(rows)
    assert small["summary"]["omitted_cases"] == len(rows) - len(small["cases"])
    assert small["summary"]["failed"] == len(rows)
    assert small["root_causes"] == doc["root_causes"]
    minimal = archive(512)
    assert minimal["summary"]["omitted_cases"] == len(rows)
    assert not minimal["cases"] and not minimal["documents"]
    with pytest.raises(Rejected, match="feedback_too_large"):
        archive(10)
