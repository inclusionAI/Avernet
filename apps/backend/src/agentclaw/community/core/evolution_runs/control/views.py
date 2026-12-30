"""Project only authorized fields. Do not pass journal specs, storage keys or device credentials through."""

import json
import re
from datetime import UTC, datetime

from . import bot_profiles, feedback, loop_policy
from .bot_evidence import case_evidence, strategy_output
from .objects import digest, page, require, segment
from .protocols import Failure, Rejected
from .repositories import patch_view
from .selection import selected, selection
from .submissions import candidate_id


def iso(ts):
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts else None


def public(value):
    if isinstance(value, dict):
        return {
            k: public(v)
            for k, v in value.items()
            if k.lower()
            not in {
                "token",
                "password",
                "authorization",
                "api_key",
                "secret",
                "access_key",
                "transcript",
                "thinking",
                "reasoning",
            }
        }
    if isinstance(value, list):
        return [public(v) for v in value]
    if isinstance(value, str):
        return re.sub(
            r"(?i)\b(?:bearer\s+|(?:password|access[_-]?key|secret|token|api_key)[=:]\s*)[^\s&]+",
            "[REDACTED]",
            value,
        )
    return value


def _failure_code(payload, state):
    # Free-form exceptions can contain storage keys or execution details.
    code = str(payload.get("error", "")).split(": ")[-1]
    if code in {
        "evaluation_request_changed",
        "evaluation_profile_unavailable",
        "invalid_evaluation_receipt",
        "invalid_diagnosis",
        "diagnosis_case_mismatch",
        "diagnosis_outcome_mismatch",
        "unexpected_failure_diagnosis",
        "invalid_scores",
        "invalid_installation",
        "candidate_changed",
        "feedback_too_large",
        "invalid_evaluation_cases",
        "evaluation_counts_mismatch",
        "evaluation_identity_mismatch",
        "feedback_changed",
        "feedback_delivery_failed",
        "feedback_target_mismatch",
        "feedback_write_failed",
        "snapshot_timeout",
        "dataset_changed",
        "evaluation_snapshot_mismatch",
        "snapshot_unavailable",
        "snapshot_resolution_failed",
        "snapshot_request_mismatch",
        "target_changed",
        "baseline_snapshot_mismatch",
        "baseline_identity_mismatch",
        "baseline_proof_missing",
    }:
        return code
    return "execution_" + state


def run_page(ctx, query):
    # Filter on journal fields first. Only the requested page needs profile
    # reads, but selection must still see the complete visible chain.
    visible = {row["id"]: row for row in ctx.rows()}
    items = []
    for row in visible.values():
        if row["payload"]["spec"]["api"].get("parent_run_id"):
            continue
        item = _summary(row)
        if all(
            query.get(k, item[k]) == item[k] for k in ("strategy_ref", "kind", "status")
        ) and query.get("since", "") <= item["created_at"] <= query.get(
            "until", "9999"
        ):
            items.append(item)
    result = page(items, query)
    result["items"] = [
        _enrich(ctx, visible[item["run_id"]], visible.get, item)
        for item in result["items"]
    ]
    return result


def summary(ctx, row, lookup=None):
    return _enrich(ctx, row, lookup, _summary(row))


def _enrich(ctx, row, lookup, result):
    choice = selection(row, lookup or ctx.row)
    p = row["payload"]
    spec = p["spec"]
    if not choice and not (spec.get("bot_experience") and spec.get("bot_eval_cases")):
        return result
    result.update(choice)
    if (
        spec["api"]
        .get("bot_policy", {})
        .get("delivery", {})
        .get("auto_apply_best_to_draft")
        and row["state"] == "completed"
        and not p.get("next_round_run_id")
    ):
        decision = choice.get("delivery_decision") or {}
        receipt = ctx.objects.read("auto-draft/" + row["id"], True)
        if receipt:
            result["auto_draft"] = receipt
        elif decision and not decision["eligible"]:
            result["auto_draft"] = {"status": "held", "reason": decision["reason"]}
        elif p.get("bot_eval_pair") or decision.get("eligible"):
            result["auto_draft"] = {"status": "pending"}
        else:
            result["auto_draft"] = {"status": "held", "reason": "no_evaluation"}
    if spec.get("bot_experience") and spec.get("bot_eval_cases"):
        try:
            profile = bot_profiles.lookup(ctx, spec)
        except Rejected as exc:
            if exc.code != "evaluation_profile_changed":
                raise
            # An unrelated or stale approval must not hide historical runs.
            # Submission, execution and delivery still use strict validation.
            profile = None
        result.update(
            evaluation_profile_id=profile["profile_id"] if profile else None,
            evaluation_profile_status=profile["status"] if profile else "unregistered",
        )
    if p.get("review"):
        return result
    ready = (
        (selected(choice, row["id"]) if choice else row["state"] == "completed")
        and (p.get("gate") or {}).get("verdict") == "PASS"
        and not spec["api"].get("scoring")
        and (
            not spec.get("bot_experience")
            or result.get("evaluation_profile_status") == "approved"
        )
    )
    result["review_status"] = "pending" if ready else "not_ready"
    if ready and spec.get("bot_experience"):
        result["stage"] = "await_human_approval"
    elif ready and spec["api"].get("loop_policy"):
        result["stage"] = "await_human_pr_approval"
    elif not ready and result["stage"] in (
        "await_human_approval",
        "await_human_pr_approval",
    ):
        result.update(stage="completed", recommendation="hold")
    return result


def _summary(row):
    p = row["payload"]
    api = p["spec"]["api"]
    mount = p.get("mount_state") or {}
    return {
        "run_id": api.get("parent_run_id", row["id"]),
        "name": api["request"].get("name"),
        **(
            {"create_pr_after_approval": True}
            if api.get("create_pr_after_approval")
            else {}
        ),
        **({"dataset": api["dataset"]} if "dataset" in api else {}),
        "strategy_ref": p["spec"]["strategy_ref"],
        "release_id": api["release_id"],
        "kind": api["request"]["target"]["kind"],
        "status": row["state"],
        "stage": p["phase"],
        "round": p.get("round_index", 1),
        **(
            {"consecutive_no_change": p["consecutive_no_change"]}
            if "consecutive_no_change" in p and row["state"] == "completed"
            else {}
        ),
        **(
            {
                "loop_root_run_id": p.get("loop_root_run_id", row["id"]),
                "max_rounds": p["spec"]["max_rounds"],
                "prior_evaluation_run_id": p.get("prior_evaluation_run_id"),
                "next_round_run_id": p.get("next_round_run_id"),
                "loop_status": p.get("loop_status")
                or (
                    "stopped:" + row["state"]
                    if row["state"] in ("failed", "expired", "cancelled")
                    else row["state"]
                ),
            }
            if p["spec"].get("max_rounds", 1) > 1
            else {}
        ),
        "created_at": iso(row["created"]),
        "deadline": iso(row["deadline"]),
        "timeouts": {
            "strategy_s": p["spec"].get("max_wall_clock_s"),
            "evaluation_s": p["spec"].get("eval_timeout_s"),
        },
        "stage_deadline": iso(
            mount.get("eval_deadline_ts") or mount.get("deadline_ts")
        ),
        "candidate_id": api.get("candidate_id") or candidate_id(row),
        "gate": None if api.get("scoring") else p.get("gate") or {"verdict": "pending"},
        "recommendation": p.get("recommendation"),
        "outcome": (
            "technical_failure"
            if row["state"] in ("failed", "expired")
            else "candidate"
            if candidate_id(row)
            else "blocked"
            if p.get("blocked_reason")
            else "no_change"
            if row["state"] == "completed"
            else None
        ),
        "review_status": (p.get("review") or {}).get(
            "decision",
            "not_ready"
            if p.get("next_round_run_id")
            or (p.get("gate") or {}).get("verdict") != "PASS"
            else "pending",
        ),
        "delivery_status": (p.get("delivery") or {}).get("status", "not_started"),
        "error": {
            "stage": p.get("phase"),
            "code": _failure_code(p, row["state"]),
            "retryable": row["state"] == "expired",
        }
        if row["state"] in ("expired", "failed")
        else None,
    }


def read(ctx, row, name):
    raw = ctx.registry.read("rsi/runs/" + row["id"] + "/" + name)
    return json.loads(raw) if raw is not None else {}


def metrics(ctx, name, query):
    """Count each strategy invocation once, even if its patch is scored repeatedly."""
    groups = {}
    for row in ctx.rows():
        spec = row["payload"]["spec"]
        if spec["strategy_ref"].split("@")[0] == name:
            groups.setdefault(spec["api"]["release_id"], []).append(row)
    result = page(sorted(groups, key=str), query)
    items = []
    for release in result["items"]:
        rows = groups[release]
        roots = [
            r for r in rows if not r["payload"]["spec"]["api"].get("parent_run_id")
        ]
        candidates = sum(bool(candidate_id(r)) for r in roots)
        durations = []
        for r in roots:
            events = ctx.objects.read("timeline/" + r["id"], True) or []
            if (
                events
                and events[-1]["status"] == r["state"]
                and r["state"] in ("completed", "failed", "cancelled", "expired")
            ):
                durations.append(
                    max(
                        0,
                        datetime.fromisoformat(events[-1]["at"]).timestamp()
                        - r["created"],
                    )
                )
        scores = {}
        for r in rows:
            p = r["payload"]
            config = p["spec"]["api"]["request"].get("evaluation")
            if not config or r["state"] != "completed":
                continue
            report = p.get("comparison") or read(
                ctx, r, "eval/output/evaluation/comparison.json"
            )
            if not (
                report.get("comparable") is True
                and report.get("comparison_mode") == "paired"
                and report.get("conditions_sha256") == p["spec"]["conditions_sha256"]
                and report.get("scheduled") == report.get("scored")
                and report.get("scored")
                and report.get("unknown_count") == 0
            ):
                continue
            key = (
                config["profile_ref"],
                report["conditions_sha256"],
                report.get("baseline_id"),
            )
            score = scores.setdefault(
                key,
                {
                    "profile_ref": key[0],
                    "conditions_sha256": key[1],
                    "baseline_id": key[2],
                    "evaluations": 0,
                    "scored": 0,
                    "regressed": 0,
                    "net": 0,
                },
            )
            score["evaluations"] += 1
            score["scored"] += report["scored"]
            score["regressed"] += report["in_scope_regression_count"]
            score["net"] += report["in_scope_resolved_delta"]
        items.append(
            {
                "release_id": release,
                "runs": len(roots),
                "candidates": candidates,
                "candidate_rate": candidates / len(roots) if roots else None,
                "mean_run_seconds": sum(durations) / len(durations)
                if durations
                else None,
                "timed_runs": len(durations),
                "comparisons": list(scores.values()),
            }
        )
    return result | {"items": items}


def worker_state(row, receipt, profile):
    if profile["kind"] != "repo":
        return None
    if row["state"] in ("expired", "cancelled", "failed"):
        return row["state"]
    if row["state"] == "running" and row["payload"]["phase"] == "eval_queued":
        if not receipt:
            return "waiting_for_worker"
        seen = datetime.fromisoformat(receipt["heartbeat_at"])
        if (datetime.now(UTC) - seen).total_seconds() > 120:
            return "heartbeat_stale"
    return receipt.get("status")


def progress(ctx, row):
    p = row["payload"]
    api = p["spec"]["api"]
    config = api["request"].get("evaluation")
    require(config, "resource_not_found", Failure.MISSING)
    plan = p["spec"].get("bot_plan")
    # Historical Bot evidence remains readable after a runtime alias is retired.
    if p["spec"].get("bot_experience"):
        frozen_cases = p["spec"].get("bot_eval_cases") or config["cases"]
        profile = {"kind": "bot", "total": len(frozen_cases)}
    elif "evaluation_total" in api:
        profile = {"kind": "repo", "total": api["evaluation_total"]}
    else:
        profile = ctx.cfg.profiles.get(config["profile_ref"])
        require(profile, "evaluation_profile_unavailable", Failure.CONFLICT)
    total = profile["total"] or len(config["cases"])
    pair = p.get("bot_eval_pair") or {}
    if plan and not pair and row["state"] == "running":
        checkpoint = read(ctx, row, "eval/bot-progress.json") or {}
        if checkpoint.get("conditions_sha256") == p["spec"]["conditions_sha256"]:
            pair = checkpoint.get("arms") or {}
    receipt = (
        read(ctx, row, "eval/progress.json")
        if profile["kind"] == "repo" and "scores" not in p and "final_cases" not in p
        else {}
    )
    if profile["kind"] == "repo" and row["state"] in ("expired", "cancelled", "failed"):
        # Late worker output is diagnostic only and cannot turn a terminal
        # failure into a scored result.
        receipt = {"heartbeat_at": receipt.get("heartbeat_at")}
    sides = {
        k: {c["case_id"]: c.get("passed") for c in pair.get(k, {}).get("cases", [])}
        for k in ("parent", "candidate")
    }
    cases = []
    raw = p["scores"] if "scores" in p else receipt.get("cases", [])
    if "final_cases" in p:
        raw = p["final_cases"]
        receipt = {"status": "completed"}
    if "scores" in p:
        receipt = {"status": "completed"}
    if pair:
        raw = [
            {
                "case_id": key,
                "baseline": value,
                "candidate": sides["candidate"].get(key),
            }
            for key, value in sides["parent"].items()
        ]
    require(
        len(raw) <= total and len({item["case_id"] for item in raw}) == len(raw),
        "invalid_progress",
        Failure.UNAVAILABLE,
    )
    for item in raw:
        before, after = item.get("baseline"), item.get("candidate")
        require(
            all(v is None or type(v) is bool for v in (before, after)),
            "invalid_score",
            Failure.UNAVAILABLE,
        )
        status = item.get("status", "completed")
        change = (
            "unknown"
            if None in (before, after)
            else "unchanged"
            if before == after
            else "improved"
            if after
            else "regressed"
        )
        cases.append(
            {
                "case_id": item["case_id"],
                "baseline": before,
                "candidate": after,
                "status": status,
                "change": change,
                "attempt": item.get("attempt", 1),
                "error_code": item.get("error_code"),
            }
        )
    if plan and pair:
        for role, side in (("parent", "baseline"), ("candidate", "candidate")):
            grades = {
                r["case_id"]: r["grade"] for r in pair[role]["cases"] if "grade" in r
            }
            for item in cases:
                if item["case_id"] in grades:
                    item[side + "_grade"] = grades[item["case_id"]]
    finished = [c for c in cases if c["status"] == "completed"]
    scored = [c for c in finished if c["change"] != "unknown"]
    running = sum(c["status"] == "running" for c in cases)
    paired = {
        "scheduled": total,
        "scored": len(scored),
        "unknown": len(finished) - len(scored),
        "baseline_passed": sum(c["baseline"] for c in scored),
        "candidate_passed": sum(c["candidate"] for c in scored),
    }
    for change in ("improved", "regressed", "unchanged"):
        paired[change] = sum(c["change"] == change for c in scored)
    paired["net"] = paired["improved"] - paired["regressed"]
    side_totals = {
        side: {
            "passed": sum(c[side] is True for c in cases),
            "scored": sum(c[side] is not None for c in cases),
        }
        for side in ("baseline", "candidate")
    }
    result = summary(ctx, row) | {
        "evaluation_id": row["id"],
        "profile_ref": config["profile_ref"],
        "total": total,
        "completed": len(finished),
        "running": running,
        "pending": total - len(finished) - running,
        "progress_percent": 100 * len(finished) // total,
        "last_heartbeat_at": receipt.get("heartbeat_at"),
        "worker_status": worker_state(row, receipt, profile),
        "raw": side_totals,
        "paired": paired,
        "conditions_sha256": p["spec"]["conditions_sha256"],
        "baseline_id": config.get("baseline_id"),
    }
    if "feedback" in p:
        result["feedback"] = p["feedback"]
    if api.get("parent_run_id") and (p["spec"].get("bot_experience") or {}).get(
        "draft_only"
    ):
        original = ctx.row(api["parent_run_id"])["payload"]
        if (original.get("review") or {}).get("evaluation_id") == row["id"]:
            result["delivery_status"] = (original.get("delivery") or {}).get(
                "status", "not_started"
            )
    if plan:
        result.update(
            benchmark_ref=plan["benchmark_ref"], evaluator_ref=plan["evaluator_ref"]
        )
        if plan["rule"]["kind"] == "llm_judge":
            result["judge_model"] = plan["rule"]["model"]
            for side in ("baseline", "candidate"):
                values = [c[side + "_grade"]["score"] for c in scored]
                paired[side + "_mean_score"] = (
                    sum(values) / len(values) if values else None
                )
    if api.get("scoring"):
        result.pop("paired")
        result.pop("baseline_id")
        result.update(mode="candidate_only", execution=api["scoring"]["execution"])
        result["raw"].pop("baseline")
        for case in cases:
            case.pop("baseline")
            case.pop("change")
    return result, cases


def resources(ctx, row):
    rid = row["id"]
    p = row["payload"]
    partition = digest(f"{ctx.environment}/{ctx.actor.tenant}/{row['scope']}".encode())
    marker = ctx.registry.read(f"rsi/strategy-bots/{partition}/{rid}")
    receipt = read(ctx, row, "strategy-chat/0.result") or read(
        ctx, row, "strategy-chat/0.started"
    )
    mount = p.get("mount_state") or {}
    status = (
        "active" if marker is not None else "released" if receipt else "not_observed"
    )
    if marker is not None and (
        row["state"] != "running" or mount.get("phase") != "strategy_running"
    ):
        status = "cleanup_pending"
    sandbox_status = mount.get("phase")
    if mount.get("sandbox_id") and row["state"] in ("failed", "expired", "cancelled"):
        cleanup = read(ctx, row, "cleanup/sandbox.json")
        sandbox_status = (
            "destroyed"
            if cleanup.get("sandbox_id") == mount["sandbox_id"]
            and cleanup.get("status") == "destroyed"
            else "cleanup_pending"
        )
    pending = marker is not None or sandbox_status == "cleanup_pending"
    return {
        "strategy_bot": {
            "temporary": True,
            "status": status,
            "bot_id": receipt.get("bot"),
        },
        "sandbox": {"id": mount.get("sandbox_id"), "phase": sandbox_status},
        "cleanup_status": "pending"
        if pending
        else "released"
        if receipt
        else "unknown",
    }


def candidate(row):
    p = row["payload"]
    cid = candidate_id(row)
    require(cid, "resource_not_found", Failure.MISSING)
    patches = p.get("repo_patches") or []
    return {
        "candidate_id": cid,
        "round": p.get("round_index", 1),
        "kind": "repo" if patches else "bot",
        "patches": [
            {
                k: v
                for k, v in item.items()
                if k
                in (
                    "repo",
                    "base_sha",
                    "bundle_sha256",
                    "changed_paths",
                    "rationale",
                    "evidence",
                )
            }
            for item in patches
        ],
        "patch_sha256": (p.get("candidate") or {}).get("patch_sha256"),
    }


def query_run(ctx, op, ids, q, row):
    p = row["payload"]
    spec = p["spec"]
    api = spec["api"]
    require(
        int(q.get("round", p.get("round_index", 1))) == p.get("round_index", 1),
        "round_not_found",
        Failure.MISSING,
    )
    if op == "feedback":
        record = feedback.fetch(ctx, row)
        if "document" in q:
            doc = record["documents"].get(q["document"])
            require(doc is not None, "resource_not_found", Failure.MISSING)
            return {"data": doc}
        return record | {"documents": sorted(record["documents"])}
    if op in ("evaluation", "cases", "case", "comparison"):
        result, cases = progress(ctx, row)
        if api.get("scoring"):
            require(
                op != "comparison" and "change" not in q,
                "resource_not_found",
                Failure.MISSING,
            )
        if op == "evaluation":
            return result
        if op == "case":
            by_id = {item["case_id"]: item for item in cases}
            found = by_id.get(ids["case_id"])
            require(found, "resource_not_found", Failure.MISSING)
            return case_evidence(ctx, row, found) if p.get("bot_eval_pair") else found
        if op == "cases":
            for field in ("status", "change"):
                if field in q:
                    cases = [case for case in cases if case[field] == q[field]]
            return page(cases, q)
        return result | {
            "comparison": p.get("comparison")
            or read(ctx, row, "eval/output/evaluation/comparison.json")
        }
    if op == "resources":
        return resources(ctx, row)
    if op == "strategy_input":
        from .experience_dataset import describe

        return {
            k: api.get(k)
            for k in ("request", "inputs", "manifest", "release_id", "template_sha256")
        } | {
            **describe(ctx, row),
            **(
                {"loop_policy": effective}
                if (effective := loop_policy.frozen(api))
                else {}
            ),
            **({"bot_policy": api["bot_policy"]} if "bot_policy" in api else {}),
            "plugin_sha256": spec["plugin_sha256"],
            "runtime_sha256": spec["runtime_overlay_sha256"],
            "repo_pins": spec["repo_pins"],
            **({"dataset": api["dataset"]} if "dataset" in api else {}),
            **({"feedback": api["feedback"]} if "feedback" in api else {}),
            "snapshot_request": api.get("snapshot_request"),
            "parent_revision": (spec.get("bot_experience") or {}).get("revision_ref"),
        }
    if op == "strategy_output":
        return strategy_output(ctx, row) | {"candidate_id": candidate_id(row)}
    if op == "candidates":
        return page([candidate(row)] if candidate_id(row) else [], q)
    if op in ("candidate", "diff"):
        require(candidate_id(row) == ids["cid"], "resource_not_found", Failure.MISSING)
        if op == "candidate":
            return candidate(row)
        if p.get("repo_patches"):
            return patch_view(p["repo_patches"])
        patch = read(ctx, row, "output/candidate/genome_patch.json")
        require(patch, "resource_not_found", Failure.MISSING)
        return {"genome_patch": patch}
    if op in ("artifacts", "artifact"):
        allowed = {
            "answer": "strategy-chat/0.result",
            "comparison": "eval/output/evaluation/comparison.json",
        }
        if op == "artifacts":
            return page(
                [{"artifact_id": k} for k, v in allowed.items() if read(ctx, row, v)], q
            )
        require(ids["aid"] in allowed, "resource_not_found", Failure.MISSING)
        value = read(ctx, row, allowed[ids["aid"]])
        require(value, "resource_not_found", Failure.MISSING)
        return {"data": value.get("content") if ids["aid"] == "answer" else value}
    if op == "events":
        events = ctx.objects.read("timeline/" + row["id"], True) or []
        after = int(q.get("after", 0))
        require(after >= 0)
        return {"items": events[after:], "next_cursor": len(events)}
    if (spec.get("bot_experience") or {}).get("draft_only"):
        receipt = p.get("delivery")
    else:
        receipt = ctx.objects.read("deliveries/" + row["id"], True)
    if (
        not receipt
        and api.get("create_pr_after_approval")
        and (p.get("review") or {}).get("decision") == "approve"
    ):
        receipt = {"status": "pending"}
    if receipt and receipt.get("job_id"):
        raw = ctx.registry.read(
            f"rsi/pr-results/{segment(ctx.environment)}/"
            + segment(receipt["job_id"])
            + ".json"
        )
        if raw:
            receipt = json.loads(raw)
    if op == "delivery":
        return {
            "review": p.get("review"),
            "delivery": receipt,
            "status": (receipt or {}).get("status", "not_started"),
        }
    result = summary(ctx, row)
    if receipt:
        result["delivery_status"] = receipt["status"]
    if op == "run":
        result.update(resources(ctx, row))
        if api["request"].get("evaluation") and candidate_id(row):
            result["evaluation"] = progress(ctx, row)[0]
        return result
    require(op in ("evaluations", "result"), "resource_not_found", Failure.MISSING)
    related = [
        r
        for r in ctx.rows()
        if r["payload"]["spec"]["api"].get("parent_run_id") == row["id"]
    ]
    if api["request"].get("evaluation") and candidate_id(row):
        related.append(row)
    comparisons = [progress(ctx, r)[0] for r in related]
    if op == "evaluations":
        return page(comparisons, q)
    return result | {
        "evaluations": comparisons,
        "candidates": [candidate(row)] if candidate_id(row) else [],
        "review": p.get("review"),
    }
