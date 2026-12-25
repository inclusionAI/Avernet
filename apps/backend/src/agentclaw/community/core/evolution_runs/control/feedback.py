"""One authorized evaluation, projected to immutable candidate-only documents."""

import json
import re
from collections import Counter

from avernet_evolution.core.evolution_strategy.feedback import (
    CAPABILITY,
    MAX_BYTES,
    SCHEMA,
)

from .objects import digest, encode, require, segment
from .protocols import Failure, Rejected
from .root_causes import analyze

CASE = re.compile(r"[A-Za-z0-9_.-]{1,256}")
CODE = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
PRIVATE = re.compile(
    r"(?i)[\x00-\x1f<>\x7f]|://|\b(?:baseline|regression|regressed|paired|comparison)\b|基线|对照组|[/\\](?:home|tmp|Users|root|etc)/|@|token|secret|password|cookie|authorization|bearer|api[_-]?key|access[_-]?key|private key|(?:sk-|AKIA|LTAI)[a-z0-9_-]{10,}|[a-z0-9+=_-]{60,}"
)
REASONS = {
    "FAIL_TEST": "Candidate failed the selected tests.",
    "FAIL_PATCH": "Candidate patch could not be applied.",
    "TIMEOUT": "Time limit exceeded.",
    "INFRA_ERROR": "Evaluation infrastructure error.",
    "DATA_ERROR": "Evaluation data error.",
    "AGENT_ERROR": "Agent execution error.",
    "POLICY_VIOLATION": "Policy violation.",
}


def _test_label(value):
    if not isinstance(value, str) or len(value) > 384:
        return None
    if (
        "::" in value
        and re.fullmatch(r"[a-zA-Z0-9_.:/-]+", value)
        and ".." not in value
        and not value.startswith("/")
    ):
        if all(_text(word, 384) for word in value.split("_") if word) and _text(
            value[:48]
        ):
            return value
    return _text(value, 384)


def _text(value, limit=240):
    if isinstance(value, str) and 0 < len(value) <= limit and not PRIVATE.search(value):
        return value.strip() or None
    return None


def _code(value):
    if _text(value, 48) and CODE.fullmatch(value):
        return value
    return None


def _case(row, info):
    passed = row["candidate"]
    outcome = "unscored" if passed is None else "passed" if passed else "failed"
    item = {
        "case_id": row["case_id"],
        "attempt": row["attempt"],
        "outcome": outcome,
        "reason_code": None,
        "reason": None,
        "root_cause": None,
        "root_cause_source": None,
        "evidence": {},
    }
    if info is not None:
        require(
            isinstance(info, dict)
            and type(info.get("attempt")) is int
            and info["attempt"] == row["attempt"]
            and "outcome" in info
            and info["outcome"] is passed,
            "diagnosis_case_mismatch",
        )
    if passed:
        require(not info, "unexpected_failure_diagnosis")
        return item
    info = info or {}
    reason = _code(info.get("reason_code")) or _code(row.get("error_code"))
    require(reason not in {"PASS", "PASSED", "RESOLVED"}, "diagnosis_outcome_mismatch")
    evidence = item["evidence"]
    for name in ("code_status", "execution_status", "failure_stage", "failure_kind"):
        if value := _code(info.get(name)):
            evidence[name] = value
    signals = info.get("signals", {})
    require(isinstance(signals, dict), "invalid_diagnosis")
    if signals:
        require(
            set(signals)
            <= {"skill_access", "post_edit_validation", "claim_consistency"}
            and all(v in ("PASS", "FAIL", "UNKNOWN", "N/A") for v in signals.values()),
            "invalid_diagnosis",
        )
        evidence["signals"] = signals
    tests = info.get("failed_tests", [])
    require(isinstance(tests, list) and len(tests) <= 20, "invalid_diagnosis")
    if not tests:
        require(info.get("failed_test_count", 0) == 0, "invalid_diagnosis")
    if tests:
        count = info.get("failed_test_count", len(tests))
        require(
            type(count) is int and len(tests) <= count <= 1000000, "invalid_diagnosis"
        )
        evidence.update(failed_test_count=count, failed_tests=[])
        for test in tests:
            require(
                isinstance(test, dict)
                and _code(test.get("status"))
                in {"FAIL", "FAILED", "ERROR", "SKIPPED", "SKIP", "MISSING", "TIMEOUT"},
                "invalid_diagnosis",
            )
            evidence["failed_tests"].append(
                {
                    "status": test["status"],
                    "group": _text(test.get("group"), 32),
                    "test_id": _test_label(test.get("test_id")),
                }
            )
    diagnosis = info.get("diagnosis") or {}
    require(isinstance(diagnosis, dict), "invalid_diagnosis")
    if kind := _code(diagnosis.get("kind")):
        evidence["diagnosis_kind"] = kind
    basis = _text(diagnosis.get("basis"))
    if basis:
        evidence["diagnosis_basis"] = basis
    cause = _text(info.get("root_cause")) or _text(diagnosis.get("root_cause"))
    detail = _text(info.get("reason")) or REASONS.get(reason)
    if tests:
        groups = Counter(
            (t["group"] or "test", t["status"]) for t in evidence["failed_tests"]
        )
        detail = (
            (detail or "Selected tests did not pass.")
            + " "
            + ", ".join(
                f"{group} {status} × {count}"
                for (group, status), count in groups.items()
            )
        )
        if evidence["failed_test_count"] > len(tests):
            detail += f" (first {len(tests)} of {evidence['failed_test_count']})"
    if "failure_stage" in evidence:
        detail = (
            (detail or reason or "Evaluation stopped.")
            + " Stage "
            + evidence["failure_stage"]
        )
    item.update(
        reason_code=reason,
        reason=detail
        or (
            "No score reported."
            if passed is None
            else "Failed without a reported reason."
        ),
        root_cause=cause,
        root_cause_source="evaluator" if cause else None,
    )
    return item


def _installation(data, case_ids, repos):
    require(isinstance(data, dict) and set(data) <= case_ids, "invalid_installation")
    for slots in data.values():
        require(isinstance(slots, dict) and set(slots) <= repos, "invalid_installation")
        for counts in slots.values():
            require(
                isinstance(counts, dict)
                and set(counts) == {"installed", "skipped"}
                and all(type(n) is int and 0 <= n <= 1000000 for n in counts.values()),
                "invalid_installation",
            )
    return data


def documents(summary, rows, source, *, findings=None):
    ids = {r["case_id"] for r in rows}
    info = source.get("diagnostics", {})
    require(isinstance(info, dict) and set(info) <= ids, "invalid_diagnosis")
    cases = [_case(row, info.get(row["case_id"])) for row in rows]
    counts = {
        o: sum(c["outcome"] == o for c in cases)
        for o in ("passed", "failed", "unscored")
    }
    summary = (
        summary
        | counts
        | {"total": len(cases), "scored": len(cases) - counts["unscored"]}
    )
    doc = render(summary, cases, findings)
    if "installation" in source:
        doc["documents"]["installation.json"] = encode(
            _installation(source["installation"], ids, set(summary["repo_pins"]))
        ).decode()
    return doc


def _report_header(counts):
    return [
        "# Evaluation report",
        "",
        f"Passed {counts['passed']} / Failed {counts['failed']} / Unscored {counts['unscored']}",
        "",
    ]


def render(summary, cases, findings=None):
    analysis = analyze(cases, findings)
    report = _report_header(summary)
    docs = {"root-causes.json": encode(analysis).decode()}
    if findings:
        lines = ["# Root cause hypotheses", ""]
        for group in dict.fromkeys(encode(v) for v in findings.values()):
            item = json.loads(group)
            ids = [key for key, v in findings.items() if v == item]
            lines.extend(
                [
                    "## " + item["category"],
                    "",
                    item["finding"],
                    "",
                    "Cases — " + ", ".join(ids),
                    "",
                    "Evidence — " + item["evidence"],
                    "",
                    "Next check — " + item["next_check"],
                    "",
                ]
            )
        docs["root-causes.md"] = "\n".join(lines)
    for index, case in enumerate(cases):
        if case["outcome"] == "passed":
            continue
        name = f"cases/{index + 1}.md"
        case["document"] = name
        lines = [
            f"## {case['case_id']} ({case['outcome']})",
            "",
            f"Attempt {case['attempt']}",
            f"Reason — {case['reason_code'] or 'unknown'} · {case['reason']}",
            f"Root cause — {case['root_cause'] or 'not reported'}",
            "",
            f"Analysis ({case['analysis']['status']}) — {case['analysis']['finding']}",
            "",
            "Evidence",
            "",
            "    " + encode(case["evidence"]).decode(),
            "",
        ]
        if case["analysis"].get("source") == "model":
            lines.extend(
                [
                    "Model evidence — " + case["analysis"]["evidence"],
                    "Next check — " + case["analysis"]["next_check"],
                    "",
                ]
            )
        docs[name] = "\n".join(lines)
        report.extend(lines)
    docs["report.md"] = "\n".join(report)
    docs["summary.json"] = encode(summary).decode()
    docs["cases.json"] = encode(cases).decode()
    return {
        "schema_version": SCHEMA,
        "summary": summary,
        "root_causes": analysis,
        "cases": cases,
        "documents": docs,
    }


def path(eid, sha):
    require(
        isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha), "invalid_feedback"
    )
    return f"rsi/runs/{segment(eid)}/eval/feedback/{sha}.json"


def _findings(result, summary, cases):
    require(
        isinstance(result, dict)
        and result.get("version") == 1
        and result.get("evaluation_id") == summary["evaluation_id"]
        and result.get("request_sha256") == summary["request_sha256"]
        and isinstance(result.get("groups"), list),
        "invalid_analysis",
    )
    failed = {
        case["case_id"]: case["attempt"]
        for case in cases
        if case["outcome"] == "failed"
        and not case["root_cause"]
        and case["reason_code"] not in {"INFRA_ERROR", "DATA_ERROR", "TIMEOUT"}
    }
    findings = {}
    for group in result["groups"]:
        require(
            isinstance(group, dict)
            and _code(group.get("category"))
            and isinstance(group.get("cases"), list)
            and group["cases"],
            "invalid_analysis",
        )
        item = {"category": group["category"]}
        for key in ("finding", "evidence", "next_check"):
            value = _text(group.get(key), 160)
            require(
                value
                and value.isprintable()
                and not any(c in value for c in "/\\[]" + chr(96)),
                "invalid_analysis",
            )
            item[key] = value
        for entry in group["cases"]:
            require(
                isinstance(entry, dict)
                and isinstance(entry.get("case_id"), str)
                and entry["case_id"] not in findings
                and type(entry.get("attempt")) is int
                and failed.get(entry["case_id"]) == entry["attempt"],
                "invalid_analysis",
            )
            findings[entry["case_id"]] = item
    return findings


def enrich(reader, doc, *, archiving=False):
    """Optional evidence never changes scores. A retry can enrich future bindings."""
    summary = doc["summary"]
    if (
        not summary.get("request_sha256")
        or summary.get("truncated")
        or not summary["failed"]
        or "root-causes.md" in doc["documents"]
    ):
        return doc
    prefix = f"rsi/runs/{segment(summary['evaluation_id'])}/eval/analysis/root-causes"
    try:
        raw = reader(prefix + ".json")
        if not raw or len(raw) > 65536:
            return doc
        result = json.loads(raw)
        findings = _findings(result, summary, doc["cases"])
        if not findings:
            return doc
        md = reader(prefix + ".md")
        if not md or len(md) > 65536 or result.get("markdown_sha256") != digest(md):
            return doc
        # Rebuild documents from checked fields only. Never mount arbitrary Markdown.
        updated = render(summary, [dict(c) for c in doc["cases"]], findings)
        if "installation.json" in doc["documents"]:
            updated["documents"]["installation.json"] = doc["documents"][
                "installation.json"
            ]
        if archiving or len(encode(updated)) <= MAX_BYTES:
            return updated
    except Exception:
        # Storage errors and malformed optional artifacts cannot invalidate a score.
        import logging

        logging.getLogger(__name__).warning(
            "evaluation_analysis_unavailable evaluation=%s", summary["evaluation_id"]
        )
    return doc


def _archive_bytes(doc):
    """Bound a fresh projection without changing the receipt or the score."""
    raw = encode(doc)
    if len(raw) <= MAX_BYTES:
        return raw

    summary = doc["summary"]
    docs = doc["documents"]
    cases = doc["cases"]
    summary.update(
        truncated=True,
        omitted_cases=0,
        omitted_case_documents=0,
        omitted_failed_tests=0,
    )
    docs["report.md"] = "\n".join(
        _report_header(summary) + ["Feedback truncated to fit the archive limit."]
    )

    def serialize():
        docs["summary.json"] = encode(summary).decode()
        return encode(doc)

    raw = serialize()
    if len(raw) <= MAX_BYTES:
        return raw

    # Remove references together with their documents. The structured outcomes
    # and grouped analysis still cover the entire evaluation.
    for case in cases:
        if name := case.pop("document", None):
            del docs[name]
            summary["omitted_case_documents"] += 1
    docs["cases.json"] = encode(cases).decode()
    raw = serialize()
    if len(raw) <= MAX_BYTES:
        return raw

    for case in cases:
        evidence = case["evidence"]
        tests = evidence.get("failed_tests", [])
        if len(tests) > 1:
            summary["omitted_failed_tests"] += len(tests) - 1
            evidence["failed_tests"] = tests[:1]
    docs["cases.json"] = encode(cases).decode()
    raw = serialize()
    if len(raw) <= MAX_BYTES:
        return raw

    # Prefer the typed SDK view over duplicate or auxiliary documents.
    for name in ("cases.json", "installation.json", "root-causes.md"):
        docs.pop(name, None)
    raw = serialize()
    if len(raw) <= MAX_BYTES:
        return raw

    # Keep complete case records in their original order. Reserving the full
    # omitted counts first gives an upper bound even as digit lengths decrease.
    summary["omitted_cases"] = len(cases)
    summary["omitted_failed_tests"] += sum(
        len(case["evidence"].get("failed_tests", [])) for case in cases
    )
    doc["cases"] = []
    remaining = MAX_BYTES - len(serialize())
    for case in cases:
        size = len(encode(case)) + bool(doc["cases"])
        if size > remaining:
            break
        remaining -= size
        doc["cases"].append(case)
        summary["omitted_cases"] -= 1
        summary["omitted_failed_tests"] -= len(case["evidence"].get("failed_tests", []))
    raw = serialize()
    if len(raw) > MAX_BYTES:
        # An exceptionally large summary takes priority over all derived views.
        docs.clear()
        doc["root_causes"] = None
        raw = encode(doc)
    require(len(raw) <= MAX_BYTES, "feedback_too_large")
    return raw


def archive(store, spec, state, payload, rows, source, *, findings=None):
    from .submissions import candidate_id

    api = payload["spec"]["api"]
    cid = candidate_id(
        {"id": api.get("parent_run_id", spec.run_id), "payload": payload}
    )
    require(cid and api.get("candidate_id", cid) == cid, "candidate_changed")
    summary = {
        "evaluation_id": spec.run_id,
        "request_sha256": state.request_sha256,
        "run_id": api.get("parent_run_id", spec.run_id),
        "candidate_id": cid,
        "profile_ref": api["request"]["evaluation"]["profile_ref"],
        "evaluator_ref": spec.evaluator_ref,
        "conditions_sha256": spec.conditions_sha256,
        "strategy_ref": spec.strategy_ref,
        "repo_pins": {k: v["sha"] for k, v in state.frozen_repos.items()},
    }
    if spec.bot_experience:
        from .bot_feedback import target_digest

        summary.update(
            bot_target_sha256=target_digest(payload["spec"]["bot_experience"]),
            bot_projection_version=2,
            candidate_revision=payload["candidate_revision"],
        )
        doc = documents(summary, rows, source, findings=findings)
    else:
        try:
            doc = documents(summary, rows, source)
        except Rejected as exc:
            # Only the optional diagnostics can be discarded. Rebuild from
            # the same verified rows, keeping installation checks in force.
            if "diagnostics" not in source or exc.code not in (
                "invalid_diagnosis",
                "diagnosis_case_mismatch",
                "diagnosis_outcome_mismatch",
                "unexpected_failure_diagnosis",
            ):
                raise
            doc = documents(
                summary | {"diagnostics_omitted": True},
                rows,
                source | {"diagnostics": {}},
            )
        doc = enrich(store.read_bytes, doc, archiving=True)
    raw = _archive_bytes(doc)
    sha = digest(raw)
    key = path(spec.run_id, sha)
    existing = store.read_bytes(key)
    if existing is None:
        # A lost write acknowledgement is ambiguous. Confirm the immutable
        # bytes instead of rewriting them or dispatching another evaluation.
        try:
            store.write_bytes(key, raw)
        except (TimeoutError, ConnectionError, RuntimeError):
            pass
        try:
            existing = store.read_bytes(key)
        except (TimeoutError, ConnectionError):
            existing = None
        if existing is None:
            existing = store.read_bytes(key)
    require(existing == raw, "feedback_write_failed", Failure.UNAVAILABLE)
    return {"evaluation_id": spec.run_id, "sha256": sha}


def read(reader, ref):
    raw = reader(path(ref["evaluation_id"], ref["sha256"]))
    require(
        raw and len(raw) <= MAX_BYTES and digest(raw) == ref["sha256"],
        "feedback_changed",
        Failure.CONFLICT,
    )
    return raw


def fetch(ctx, row):
    ref = row["payload"].get("feedback")
    require(
        row["state"] == "completed" and ref and ref["evaluation_id"] == row["id"],
        "feedback_not_ready",
        Failure.MISSING,
    )
    return enrich(ctx.registry.read, json.loads(read(ctx.registry.read, ref)))


def _check_legacy_bot_feedback(row):
    # The original frozen questions determine exposure, even if a later run
    # switched benchmarks. Never rewrite an already pinned input in place.
    require(row, "feedback_not_ready", Failure.MISSING)
    frozen = row["payload"]["spec"]
    rule = (frozen.get("bot_plan") or {}).get("rule", {})
    if rule.get("kind") == "llm_judge":
        cases = frozen.get("bot_eval_cases")
        require(
            cases and not any(case.get("reference") for case in cases),
            "feedback_requires_reevaluation",
            Failure.CONFLICT,
        )


def bind(ctx, config, needs, target):
    require(
        CAPABILITY in needs and not target.get("independent_targets"),
        "feedback_not_supported",
    )
    require(
        isinstance(config, dict) and set(config) == {"evaluation_id"},
        "invalid_feedback",
    )
    row = ctx.row(segment(config["evaluation_id"]))
    record = fetch(ctx, row)
    p = row["payload"]
    if bot := target.get("bot_experience"):
        from .bot_feedback import target_digest

        require(
            record["summary"]["evaluation_id"] == row["id"]
            and record["summary"].get("bot_target_sha256") == target_digest(bot),
            "feedback_target_mismatch",
            Failure.CONFLICT,
        )
        if record["summary"].get("bot_projection_version") != 2:
            _check_legacy_bot_feedback(row)
        return p["feedback"]
    require(
        not p["spec"].get("bot_experience"),
        "feedback_target_mismatch",
        Failure.CONFLICT,
    )
    require(
        record["summary"]["evaluation_id"] == row["id"]
        and sorted(p["spec"]["repo_allowlist"]) == sorted(target["repo_allowlist"]),
        "feedback_target_mismatch",
        Failure.CONFLICT,
    )
    pins = record["summary"]["repo_pins"]
    if target["repo_pins"]:
        require(
            dict(pin.split("=", 1) for pin in target["repo_pins"]) == pins,
            "feedback_target_mismatch",
            Failure.CONFLICT,
        )
    ref = p["feedback"]
    raw = encode(record)
    sha = digest(raw)
    if sha != ref["sha256"]:
        # A successfully retried analysis creates a new immutable input. Previously
        # bound runs retain the original snapshot, even when dispatch is delayed.
        ctx.registry.create(path(row["id"], sha), raw)
        ref = {"evaluation_id": row["id"], "sha256": sha}
    return ref


def stage(store, spec, ref, *, journal=None):
    raw = read(store.read_bytes, ref)
    summary = json.loads(raw)["summary"]
    require(
        summary["evaluation_id"] == ref["evaluation_id"]
        and summary["repo_pins"] == dict(v.split("=", 1) for v in spec.repo_pins),
        "feedback_target_mismatch",
        Failure.CONFLICT,
    )
    if spec.bot_experience:
        from dataclasses import asdict
        from .bot_feedback import target_digest

        require(
            summary.get("bot_target_sha256")
            == target_digest(asdict(spec.bot_experience)),
            "feedback_target_mismatch",
            Failure.CONFLICT,
        )
        if summary.get("bot_projection_version") != 2:
            require(journal is not None, "feedback_not_ready", Failure.MISSING)
            _check_legacy_bot_feedback(journal.get(spec.scope, ref["evaluation_id"]))
    key = spec.run_oss_prefix() + "/input/evaluation/" + ref["sha256"] + ".json"
    store.write_bytes(key, raw)
    require(
        store.read_bytes(key) == raw, "feedback_delivery_failed", Failure.UNAVAILABLE
    )
    return summary


def stage_candidate(store, journal, spec, payload, summary):
    """Materialize the exact evaluated diffs separately from prompt-facing feedback."""
    from .repositories import verified_patches
    from .submissions import candidate_id

    api = payload["spec"]["api"]
    ref = api["feedback"]
    parent = journal.get(spec.scope, ref["evaluation_id"])
    require(
        parent and parent["state"] == "completed",
        "missing_parent_candidate",
        Failure.CONFLICT,
    )
    previous = parent["payload"]
    frozen = previous["spec"]
    require(
        previous.get("feedback") == ref
        and summary["run_id"] == parent["id"]
        and summary["candidate_id"] == candidate_id(parent)
        and all(
            frozen["api"][k] == api[k]
            for k in ("owner", "tenant", "environment", "release_id")
        )
        and frozen["repo_allowlist"] == payload["spec"]["repo_allowlist"]
        and frozen["repo_pins"] == payload["spec"]["repo_pins"],
        "candidate_changed",
        Failure.CONFLICT,
    )
    if spec.bot_experience:
        from .bot_feedback import stage_genome

        return stage_genome(store, spec, payload, previous, summary)
    patches = verified_patches(
        previous["repo_patches"], previous["mount_state"]["frozen_repos"]
    )
    raw = encode({patch["repo"]: patch["unified_diff"] for patch in patches})
    require(len(raw) <= MAX_BYTES, "candidate_too_large")
    sha = digest(raw)
    key = spec.run_oss_prefix() + "/input/evaluation/" + sha + ".json"
    store.write_bytes(key, raw)
    require(
        store.read_bytes(key) == raw, "candidate_delivery_failed", Failure.UNAVAILABLE
    )
    return sha
