"""Require matching, complete paired evidence for review and subsequent delivery."""

from . import bot_profiles, submissions, views
from .objects import digest, encode, now, require
from .protocols import Failure
from .selection import selected, selection


def review_evidence(ctx, row, evaluation):
    """Bind a decision to the exact evaluation, not just a mutable PASS flag."""
    p = evaluation["payload"]
    spec = p["spec"]
    api = spec["api"]
    cid = submissions.candidate_id(row)
    # Inspect the evaluation payload here, never the source run's successor.
    # An explicit evaluation has its own journal entry and no automatic
    # successor. It still needs the exact candidate and full evidence below.
    choice = selection(evaluation, lambda rid: ctx.row(rid))
    require(
        row["state"] == evaluation["state"] == "completed"
        and (
            selected(choice, evaluation["id"])
            if choice
            else not p.get("next_round_run_id")
        )
        and cid
        and api.get("parent_run_id", evaluation["id"]) == row["id"]
        and api.get("candidate_id", cid) == cid
        and (p.get("gate") or {}).get("verdict") == "PASS",
        "approval_not_ready",
        Failure.CONFLICT,
    )
    config = api["request"].get("evaluation") or {}
    if spec.get("bot_experience"):
        from .bot_catalog import verified_cases

        require(
            bot_profiles.approved(ctx, spec) and bool(verified_cases(spec)),
            "approval_not_ready",
            Failure.CONFLICT,
        )
        report = p.get("comparison")
        count = len(spec["bot_eval_cases"])
    else:
        require(
            config.get("profile_ref") == ctx.cfg.approval_profiles["repo"],
            "full_evaluation_required",
            Failure.CONFLICT,
        )
        require(
            p.get("repo_patches") == row["payload"].get("repo_patches"),
            "candidate_changed",
            Failure.CONFLICT,
        )
        report = views.read(ctx, evaluation, "eval/output/evaluation/comparison.json")
        if p.get("feedback"):
            from avernet_evolution.core.evolution_verify.rsi_gate import (
                ComparisonReport,
            )

            require(
                ComparisonReport.model_validate(report).model_dump(mode="json")
                == p.get("comparison"),
                "evaluation_changed",
                Failure.CONFLICT,
            )
        if api.get("baseline"):
            require(
                report.get("baseline_id") == api["baseline"]["baseline_id"],
                "baseline_identity_mismatch",
                Failure.CONFLICT,
            )
        count = ctx.cfg.profiles[ctx.cfg.approval_profiles["repo"]]["total"]
        require(
            report.get("scope_mode") == "full"
            and spec["conditions_sha256"]
            == ctx.cfg.profiles[ctx.cfg.approval_profiles["repo"]]["conditions_sha256"],
            "conditions_changed",
            Failure.CONFLICT,
        )
    require(
        report
        and report.get("comparison_mode") == "paired"
        and report.get("comparable") is True
        and report.get("conditions_sha256") == spec["conditions_sha256"]
        and report.get("scheduled") == report.get("scored") == count
        and report.get("unknown_count") == report.get("policy_violations") == 0,
        "incomplete_evaluation",
        Failure.CONFLICT,
    )
    return digest(
        encode(
            [
                cid,
                spec.get("repo_pins"),
                spec.get("bot_experience"),
                p.get("candidate_revision"),
                *(
                    [p.get("evidence"), p.get("parent_revision")]
                    if (spec.get("bot_experience") or {}).get("draft_only")
                    else []
                ),
                *([api["baseline"]] if api.get("baseline") else []),
                config,
                report,
                p["gate"],
            ]
        )
    )


def review(ctx, row, body, *, before_save=None):
    evaluation = ctx.row(body["evaluation_id"])
    e = evaluation["payload"]
    require(
        body["candidate_id"] == submissions.candidate_id(row),
        "approval_not_ready",
        Failure.CONFLICT,
    )
    evidence = review_evidence(ctx, row, evaluation)
    require(
        body["decision"] in ("approve", "reject")
        and 0 < len(body["reason"].strip()) <= 1000
    )
    if e["spec"].get("bot_experience"):
        require(
            e["spec"]["bot_experience"]["owner_id"] == ctx.actor.owner,
            "owner_required",
            Failure.DENIED,
        )
    doc = {k: body[k] for k in ("candidate_id", "evaluation_id", "decision", "reason")}
    doc["evidence_sha256"] = evidence
    if before_save:
        before_save(ctx, row)
    saved = ctx.journal.record_review(
        row, doc | {"operator": ctx.actor.owner, "at": now()}
    )
    require(
        all(saved.get(k) == v for k, v in doc.items()),
        "review_conflict",
        Failure.CONFLICT,
    )
    return saved
