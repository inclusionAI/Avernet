"""Validate the final receiver evidence before exposing a verdict or a feedback snapshot."""

import json
import time
from dataclasses import replace

from avernet_evolution.core.evolution_verify.rsi_gate import (
    decide_promotion_action,
    evaluate_conservative_gate,
)

from . import feedback, scoring
from .objects import digest, require
from .protocols import Failure
from .repositories import verified_patches


def freeze_paired_total(spec, profiles):
    """Recover pre-upgrade paired runs only from the same trusted profile."""
    api = spec.get("api") or {}
    if (
        api.get("mode") not in ("strategy_and_eval", "evaluation")
        or spec.get("bot_experience")
        or api.get("scoring")
        or "evaluation_total" in api
    ):
        return spec
    config = api.get("request", {}).get("evaluation") or {}
    profile = profiles.get(config.get("profile_ref"))
    require(
        profile
        and profile.get("kind") == "repo"
        and profile.get("mode", "paired") == "paired"
        and spec.get("evaluator_ref")
        and spec.get("conditions_sha256")
        and profile.get("evaluator_ref") == spec["evaluator_ref"]
        and profile.get("conditions_sha256") == spec["conditions_sha256"]
        and type(profile.get("total")) is int
        and profile["total"] > 0,
        "evaluation_profile_unavailable",
        Failure.CONFLICT,
    )
    return spec | {"api": api | {"evaluation_total": profile["total"]}}


def recover_dispatch(store, job_key, state, spec, payload, now):
    """Old hosts pinned the request only in the host-owned dispatch marker."""
    require(
        state.phase == "eval_queued"
        and state.run_id == spec.run_id
        and state.eval_deadline_ts is not None
        and state.request_sha256 is None,
        "evaluation_request_changed",
    )
    raw = store.read_bytes(job_key)
    if raw is None:
        # A transiently unavailable marker must not trigger a second dispatch.
        require(
            (time.time() if now is None else now) < state.eval_deadline_ts,
            "evaluation_dispatch_unavailable",
            Failure.UNAVAILABLE,
        )
        return state
    try:
        job = json.loads(raw)
    except (ValueError, UnicodeError):
        job = None
    require(
        isinstance(job, dict)
        and job.get("run_id") == spec.run_id
        and type(job.get("deadline")) in (int, float)
        and job["deadline"] == state.eval_deadline_ts
        and isinstance(job.get("request_sha256"), str),
        "evaluation_request_changed",
    )
    recovered = replace(state, request_sha256=job["request_sha256"])
    validate_request(store, recovered, spec, payload)
    return recovered


def validate_request(store, state, spec, payload):
    raw = store.read_bytes(spec.run_oss_prefix() + "/eval/request.json")
    require(
        raw and state.request_sha256 and digest(raw) == state.request_sha256,
        "evaluation_request_changed",
    )
    request = json.loads(raw)
    require(
        request["run_id"] == spec.run_id
        and request["attempt"] == spec.attempt
        and request["evaluator_ref"] == spec.evaluator_ref
        and request["conditions_sha256"] == spec.conditions_sha256
        and request["benchmark_mode"] == state.benchmark_mode
        and request["frozen_repos"] == state.frozen_repos
        and request["repo_patches"]
        == verified_patches(payload["repo_patches"], state.frozen_repos),
        "evaluation_request_changed",
    )


def validate_report(report, spec, total, rows):
    require(
        report.comparison_mode == "paired"
        and report.conditions_sha256 == spec.conditions_sha256
        and report.scheduled == total
        and report.scored + report.unknown_count == total
        and report.comparison_id in (spec.run_id, "rsi-cmp-" + spec.run_id),
        "evaluation_identity_mismatch",
    )
    if rows is None:
        return report
    require(isinstance(rows, list) and len(rows) == total, "invalid_evaluation_cases")
    seen = set()
    for c in rows:
        require(
            isinstance(c, dict)
            and isinstance(c.get("case_id"), str)
            and feedback.CASE.fullmatch(c["case_id"])
            and c["case_id"] not in seen
            and c.get("status") == "completed"
            and type(c.get("attempt")) is int
            and c["attempt"] >= 1
            and all(
                k in c and (c[k] is None or type(c[k]) is bool)
                for k in ("candidate", "baseline")
            )
            and (
                c.get("error_code") is None
                or (
                    (c["candidate"] is None or c["baseline"] is None)
                    and (
                        c["error_code"] == "unscored" or feedback._code(c["error_code"])
                    )
                )
            ),
            "invalid_evaluation_cases",
        )
        seen.add(c["case_id"])
    pairs = [
        c for c in rows if c["candidate"] is not None and c["baseline"] is not None
    ]
    # Some receivers count complete pairs. The bridge counts candidate
    # scores, and treats an unscored arm as unresolved for the raw delta.
    candidate_count = sum(c["candidate"] is not None for c in rows)
    require(
        report.scored in (len(pairs), candidate_count), "evaluation_counts_mismatch"
    )
    normalized = {"scored": len(pairs), "unknown_count": total - len(pairs)}
    if report.scope_mode == "full":
        regressions = {
            c["case_id"] for c in pairs if c["baseline"] and not c["candidate"]
        }
        delta = sum(int(c["candidate"]) - int(c["baseline"]) for c in pairs)
        normalized.update(
            in_scope_regression_count=len(regressions),
            in_scope_resolved_delta=delta,
        )
        if report.scored != len(pairs) or report.in_scope_regression_count != len(
            regressions
        ):
            require(report.scored == candidate_count, "evaluation_counts_mismatch")
            regressions = {
                c["case_id"] for c in rows if c["baseline"] and not c["candidate"]
            }
            delta = sum(
                int(c["candidate"] is True) - int(c["baseline"] is True) for c in rows
            )
        require(
            report.in_scope_regression_count == len(regressions)
            and report.in_scope_resolved_delta == delta,
            "evaluation_counts_mismatch",
        )
        if report.needs_paired_confirmation_ids:
            require(
                set(report.needs_paired_confirmation_ids) == regressions
                and len(report.needs_paired_confirmation_ids) == len(regressions),
                "evaluation_counts_mismatch",
            )
        if report.paired_confirmation:
            confirmation = report.paired_confirmation
            require(
                set(confirmation.instance_ids) == regressions
                and len(confirmation.instance_ids) == len(regressions)
                and all(
                    set(scores) == regressions
                    and all(0 <= v <= confirmation.k for v in scores.values())
                    for scores in (
                        confirmation.before_passes,
                        confirmation.after_passes,
                    )
                ),
                "invalid_confirmation",
            )

    if report.scored == len(pairs):
        return report
    # Preserve the immutable receiver artifact. Only the complete pairs
    # contribute to the host comparison. No confirmation can fill a missing arm.
    normalized.update(needs_paired_confirmation_ids=[], paired_confirmation=None)
    return report.model_copy(update=normalized)


def settle(store, spec, state, payload, now, settle_pair, *, repo_patches):
    ts = time.time() if now is None else now
    root = spec.run_oss_prefix() + "/eval/"
    api = payload["spec"]["api"]
    if state.benchmark_mode == scoring.MODE:
        next_state, result = scoring.settle(store, spec, state, ts, api["scoring"])
        if result is None:
            return next_state, None
        validate_request(store, state, spec, payload)
        source = result.receipt
        rows = result.scores
    else:
        # The mounted driver checks for an existing result before expiring
        # missing output. A delayed poll must still settle complete evidence.
        next_state, result = settle_pair()
        if result is None:
            return next_state, None
        validate_request(store, state, spec, payload)
        total = api.get("evaluation_total")
        require(type(total) is int and total > 0, "evaluation_profile_unavailable")
        validate_report(result.comparison, spec, total, None)
        # The receiver publishes result.json before the final heartbeat. A running
        # heartbeat can still describe an earlier attempt, so never freeze it.
        raw = store.read_bytes(root + "progress.json")
        source = json.loads(raw) if raw else {}
        require(isinstance(source, dict), "invalid_evaluation_receipt")
        if "request_sha256" in source:
            require(
                source["request_sha256"] == state.request_sha256,
                "evaluation_request_changed",
            )
        if source.get("status") in (
            "failed",
            "cancelled",
            "expired",
            "delivery_uncertain",
        ):
            return replace(state, phase="failed", error="evaluation_failed"), None
        if source.get("status") != "completed":
            if state.eval_deadline_ts is not None and ts >= state.eval_deadline_ts:
                return replace(
                    state, phase="failed", error="eval_deadline_exceeded"
                ), None
            return state, None
        # Older receivers only bind the final result. Never accept an
        # unbound pair, or substitute the marker for an explicit mismatch.
        require(
            "request_sha256" in source
            or (result.receipt or {}).get("request_sha256") == state.request_sha256,
            "evaluation_request_changed",
        )
        rows = source.get("cases")
        require(isinstance(rows, list), "invalid_evaluation_cases")
        rows = [{"attempt": 1, **row} if isinstance(row, dict) else row for row in rows]
        report = validate_report(result.comparison, spec, total, rows)
        if report is not result.comparison:
            # The raw candidate-only denominator may have produced a PASS
            # and a pending approval. Re-evaluate both with the paired counts.
            gate = evaluate_conservative_gate(report)
            result = replace(
                result,
                comparison=report,
                gate=gate,
                promotion=decide_promotion_action(spec.ceiling, gate, repo_patches),
            )
            next_state = replace(next_state, phase="completed")
        result = replace(
            result,
            final_cases=[
                {
                    k: r.get(k)
                    for k in (
                        "case_id",
                        "baseline",
                        "candidate",
                        "status",
                        "attempt",
                        "error_code",
                    )
                }
                for r in rows
            ],
        )
        # An error on the missing baseline is not a candidate failure.
        rows = [
            row | {"error_code": None}
            if row["baseline"] is None and row["candidate"] is not None
            else row
            for row in rows
        ]
    ref = feedback.archive(store, spec, state, payload, rows, source)
    return next_state, replace(result, feedback=ref, receipt=None)
