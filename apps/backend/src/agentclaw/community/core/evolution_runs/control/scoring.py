"""Opt-in, score-only repository jobs. They never create baselines or promotion gates."""

import json
import re
from dataclasses import replace

from ..mount_run_coordinator import EvaluationSettlement
from .objects import digest, require

MODE = "candidate_only"


def settings(config, profile):
    limits = profile["limits"]
    require(
        set(config) <= {"profile_ref", "mode", "timeout_s", *limits}
        and config.get("mode") == MODE,
        "incompatible_profile",
    )
    values = {}
    for key, bounds in limits.items():
        value = config.get(key, bounds["default"])
        require(
            type(value) is int and bounds["min"] <= value <= bounds["max"],
            "invalid_execution_budget",
        )
        values[key] = value
    return {"total": profile["total"], "execution": values}


def settle(store, spec, state, now, scoring):
    root = spec.run_oss_prefix() + "/eval/"
    raw = store.read_bytes(root + "output/result.json")
    if now >= state.eval_deadline_ts:
        return replace(state, phase="failed", error="eval_deadline_exceeded"), None
    if raw is None:
        return state, None
    result = json.loads(raw)
    request = store.read_bytes(root + "request.json")
    require(
        result.get("run_id") == spec.run_id
        and type(result.get("attempt", 1)) is int
        and result.get("attempt", 1) == spec.attempt
        and result.get("ref") == spec.evaluator_ref
        and result.get("request_sha256") == digest(request)
        and result.get("evaluation_kind") == MODE
        and result.get("conditions_sha256") == spec.conditions_sha256,
        "invalid_evaluation_receipt",
    )
    if result.get("status") == "failed":
        return replace(state, phase="failed", error="evaluation_failed"), None
    rows = result.get("cases")
    require(
        result.get("status") == "completed"
        and isinstance(rows, list)
        and len(rows) == scoring["total"]
        and all(
            isinstance(r, dict)
            and set(r) == {"case_id", "candidate", "status", "attempt", "error_code"}
            and isinstance(r["case_id"], str)
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", r["case_id"])
            and r["status"] == "completed"
            and type(r["attempt"]) is int
            and r["attempt"] >= 1
            and (
                (type(r["candidate"]) is bool and r["error_code"] is None)
                or (r["candidate"] is None and r["error_code"] == "unscored")
            )
            for r in rows
        )
        and len({r["case_id"] for r in rows}) == len(rows),
        "invalid_scores",
    )
    return replace(state, phase="completed"), EvaluationSettlement(
        kind=MODE, scores=rows, receipt=result
    )
