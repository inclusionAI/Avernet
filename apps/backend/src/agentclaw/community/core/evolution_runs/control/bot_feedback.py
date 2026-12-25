"""Candidate-only Bot feedback and the separately pinned, evaluated Genome edits."""

import json
from typing import get_args

from . import feedback
from .bot_catalog import verified_cases
from .bot_judge import DiagnosisCategory
from .objects import digest, encode, require
from .protocols import Failure
from .rounds import is_loop


def target_digest(snapshot):
    return digest(
        encode(
            [
                snapshot.get(k)
                for k in ("bot_id", "entity_id", "owner_id", "actor_id", "revision_ref")
            ]
            + [sorted(snapshot.get("allowed_genes", ()))]
        )
    )


def save_genome(store, root, payload, changes):
    """Pin exactly the changed members verified by the evaluator, outside prompt data."""
    if not is_loop(payload):
        return {}
    data = encode(
        {
            "revision": payload["candidate_revision"],
            "base": payload["parent_revision"],
            "files": {name: data.decode("utf-8") for name, data in changes.items()},
        }
    )
    sha = digest(data)
    key = root + "/eval/genome/" + sha + ".json"
    store.write_bytes(key, data)
    require(
        store.read_bytes(key) == data, "candidate_delivery_failed", Failure.UNAVAILABLE
    )
    return {"genome_sha256": sha}


def stage_genome(store, spec, payload, previous, summary):
    sha = previous.get("genome_sha256")
    require(
        sha
        and previous["spec"]["bot_experience"] == payload["spec"]["bot_experience"]
        and previous["spec"]["conditions_sha256"] == spec.conditions_sha256
        and summary["candidate_revision"] == previous["candidate_revision"]
        and previous["parent_revision"] == spec.bot_experience.revision_ref,
        "candidate_changed",
        Failure.CONFLICT,
    )
    key = f"rsi/runs/{summary['evaluation_id']}/eval/genome/{sha}.json"
    raw = store.read_bytes(key)
    require(raw and digest(raw) == sha, "candidate_changed", Failure.CONFLICT)
    path = spec.run_oss_prefix() + "/input/evaluation/" + sha + ".json"
    store.write_bytes(path, raw)
    require(
        store.read_bytes(path) == raw, "candidate_delivery_failed", Failure.UNAVAILABLE
    )
    return sha


def _project(case, row, rule):
    passed = row["passed"]
    require(passed is None or type(passed) is bool, "invalid_score")
    if passed is None:
        return {"reason_code": "UNSCORED"}, None
    if rule["kind"] == "keywords":
        matches = row["matches"]
        require(
            len(matches) == len(case["keywords"])
            and all(type(x) is bool for x in matches)
            and all(matches) == passed,
            "invalid_keyword_evidence",
        )
        if passed:
            return None, None
        # Never teach a hidden answer key to the optimizer.
        missing = [str(i + 1) for i, ok in enumerate(matches) if not ok]
        return {
            "reason_code": "MISSING_KEYWORDS",
            "reason": f"Final answer missed {len(missing)} of {len(matches)} required terms (positions {', '.join(missing)}).",
        }, None
    grade = row["grade"]
    require(
        type(grade.get("score")) is int
        and 1 <= grade["score"] <= 10
        and (grade["score"] >= rule["pass_score"]) == passed,
        "invalid_judge_evidence",
    )
    if passed:
        return None, None
    info = {
        "reason_code": "BELOW_THRESHOLD",
        "reason": f"Conversation score {grade['score']}/10 below threshold {rule['pass_score']}/10.",
    }
    if case.get("reference"):
        # Trust the frozen question, not the shape of a (possibly older) grade.
        # Only an enumerated category can supplement the numeric observation.
        finding = grade.get("diagnosis")
        category = finding.get("category") if isinstance(finding, dict) else None
        if category in get_args(DiagnosisCategory):
            # Keep the category in the strategy brief. The only basis is
            # our own numeric observation, never free text from the judge.
            info["diagnosis"] = {"kind": category.upper(), "basis": info["reason"]}
        return info, None
    # Screen the entire explanation before shortening it for the feedback brief.
    if reason := feedback._text(grade.get("reason"), 512):
        info["reason"] = reason if len(reason) <= 240 else reason[:239].rstrip() + "…"
    diagnosis = grade.get("diagnosis")
    if not diagnosis or not all(
        feedback._text(diagnosis.get(k))
        for k in ("root_cause", "evidence", "suggestion")
    ):
        return info, None
    return info, {
        "category": diagnosis["category"].upper(),
        "finding": diagnosis["root_cause"],
        "evidence": diagnosis["evidence"],
        "next_check": diagnosis["suggestion"],
        "confidence": diagnosis["confidence"],
    }


def archive(store, spec, state, payload):
    frozen = payload["spec"]
    cases = verified_cases(frozen)
    pair = payload["bot_eval_pair"]
    path = "evaluation/pair.json"
    raw = store.read_bytes(spec.run_oss_prefix() + "/eval/output/" + path)
    require(
        raw
        and "sha256:" + digest(raw) == payload["evidence"][path]
        and json.loads(raw) == pair,
        "evaluation_changed",
        Failure.CONFLICT,
    )
    rule = frozen.get("bot_plan", {}).get("rule", {"kind": "keywords"})
    rows, details, findings = [], {}, {}
    for i, (case, row) in enumerate(
        zip(cases, pair["candidate"]["cases"], strict=True)
    ):
        cid = case.get("case_id", str(i))
        require(row["case_id"] == cid, "unexpected_bot_case")
        info, model = _project(case, row, rule)
        rows.append({"case_id": cid, "candidate": row["passed"], "attempt": 1})
        if info:
            details[cid] = info | {"attempt": 1, "outcome": row["passed"]}
        if model:
            findings[cid] = model
    return feedback.archive(
        store, spec, state, payload, rows, {"diagnostics": details}, findings=findings
    )
