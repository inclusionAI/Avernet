"""Analyze one candidate. The compact view groups related signals, never raw traces."""

from .objects import encode

MAX_BRIEF_BYTES = 4096
SAMPLES = 3
CHECKS = {
    "VALIDATION_GAP": "Re-run the affected checks after the last edit.",
    "SKILL_ACCESS": "Check skill installation and discovery before editing instructions.",
    "MISSING_TESTS": "Verify test selection and collection before changing the solution.",
    "INCOMPLETE_FIX": "Inspect the unmet requirement in the failing test and add a targeted check.",
    "COMPATIBILITY": "Reproduce the failing existing behavior and preserve its contract.",
    "INFRA_ERROR": "Verify the evaluator environment before attributing the result to code.",
    "DATA_ERROR": "Verify the evaluation inputs.",
    "TIMEOUT": "Inspect the stage that exhausted its time budget.",
}


def classify(case):
    """Separate evaluator assertions, hypotheses and observations without a known cause."""
    evidence = case["evidence"]
    code = case["reason_code"]
    if case["root_cause"]:
        return "reported", code or "REPORTED", case["root_cause"]
    if (
        code in {"INFRA_ERROR", "DATA_ERROR", "TIMEOUT"}
        or case["outcome"] == "unscored"
    ):
        # Unknown scores must never turn into suggestions to change the candidate.
        return "unknown", code or "UNSCORED", case["reason"]
    signals = evidence.get("signals", {})
    if signals.get("skill_access") == "FAIL":
        return (
            "hypothesis",
            "SKILL_ACCESS",
            "Required guidance may not have reached the agent.",
        )
    if signals.get("post_edit_validation") == "FAIL":
        return (
            "hypothesis",
            "VALIDATION_GAP",
            "Final edits may have escaped validation.",
        )
    if evidence.get("diagnosis_basis"):
        return (
            "hypothesis",
            evidence.get("diagnosis_kind", "DIAGNOSIS"),
            evidence["diagnosis_basis"],
        )
    tests = evidence.get("failed_tests", [])
    if tests:
        if all(t["status"] == "MISSING" for t in tests):
            return "unknown", "MISSING_TESTS", "Selected tests have no recorded result."
        if any(
            t["group"] == "pass_to_pass" and t["status"] in {"FAIL", "FAILED", "ERROR"}
            for t in tests
        ):
            return (
                "hypothesis",
                "COMPATIBILITY",
                "The change may break an existing behavior.",
            )
        if any(
            t["group"] == "fail_to_pass" and t["status"] in {"FAIL", "FAILED"}
            for t in tests
        ):
            return (
                "hypothesis",
                "INCOMPLETE_FIX",
                "The implementation may miss a required behavior.",
            )
    return "unknown", code or "UNDIAGNOSED", case["reason"]


def analyze(cases, findings=None):
    groups = {}
    counts = {"reported": 0, "hypothesis": 0, "unknown": 0}
    for case in cases:
        if case["outcome"] == "passed":
            continue
        status, category, finding = classify(case)
        model = (findings or {}).get(case["case_id"])
        if model:
            status, category, finding = (
                "hypothesis",
                model["category"],
                model["finding"],
            )
        counts[status] += 1
        case["analysis"] = {"status": status, "category": category, "finding": finding}
        if model:
            case["analysis"].update(source="model", **model)
        key = (status, category, finding, case["outcome"], encode(model))
        item = groups.setdefault(
            key,
            {
                **case["analysis"],
                "outcome": case["outcome"],
                "count": 0,
                "examples": [],
            },
        )
        if not model and status != "reported" and category in CHECKS:
            item["next_check"] = CHECKS[category]
        item["count"] += 1
        if len(item["examples"]) < SAMPLES:
            sample = {"case_id": case["case_id"]}
            evidence = case["evidence"]
            tests = evidence.get("failed_tests", [])
            if tests:
                group = {
                    "COMPATIBILITY": "pass_to_pass",
                    "INCOMPLETE_FIX": "fail_to_pass",
                }.get(category)
                test = next(
                    (
                        t
                        for t in tests
                        if t["test_id"]
                        and t["status"] in {"FAIL", "FAILED", "ERROR"}
                        and (group is None or t["group"] == group)
                    ),
                    tests[0],
                )
                if test["test_id"]:
                    sample["test"] = test["test_id"].split("::")[-1][:100]
            if evidence.get("failure_stage"):
                sample["stage"] = evidence["failure_stage"]
            for name, value in evidence.get("signals", {}).items():
                if value == "FAIL":
                    sample[name] = value
            item["examples"].append(sample)

    brief = {
        "version": 1,
        "counts": counts,
        "groups": [],
        "omitted_cases": sum(counts.values()),
    }
    for group in sorted(
        groups.values(),
        key=lambda g: (
            g["outcome"] == "unscored",
            g["status"] != "reported",
            g.get("source") != "model",
            -g["count"],
            g["category"],
        ),
    ):
        # Account for multibyte text and escaping. Never truncate serialized JSON.
        for n in range(len(group["examples"]), 0, -1):
            candidate = group | {"examples": group["examples"][:n]}
            if (
                len(encode(brief | {"groups": brief["groups"] + [candidate]}))
                <= MAX_BRIEF_BYTES
            ):
                brief["groups"].append(candidate)
                brief["omitted_cases"] -= n
                break
    return brief
