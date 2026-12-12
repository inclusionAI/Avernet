"""Render a PR stamp and report whether the collected evidence permits merge."""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REVISION_FIELDS = ("avernet_sha", "ocb_sha", "gitlink_sha")
MIXED_TARGETS = (
    "Results contain multiple revisions or profiles; supply one target per stamp."
)


def _same_revision(first: str, second: str) -> bool:
    if first == second:
        return True
    # Legacy result.json may store Git's abbreviated SHA.
    old, new = sorted((first.lower(), second.lower()), key=len)
    return bool(
        re.fullmatch(r"[0-9a-f]{7,64}", new)
        and re.fullmatch(r"[0-9a-f]{7,64}", old)
        and new.startswith(old)
    )


def _revision(result: dict[str, Any]) -> dict[str, str]:
    meta = result.get("meta") or {}
    revisions = dict(meta.get("revision") or {})
    revisions.setdefault(
        "avernet_sha", (result.get("source_revision") or {}).get("avernet")
    )
    return {
        key: revisions[key]
        for key in REVISION_FIELDS
        if revisions.get(key) not in (None, "", "unknown")
    }


def _cleanup_failed(result: dict[str, Any]) -> bool:
    cleanup = result.get("cleanup") or {}
    return cleanup.get("status") == "FAIL" or any(
        item.get("status") == "FAIL" for item in (cleanup.get("items") or [])
    )


@dataclass(frozen=True)
class Stamp:
    markdown: str
    blocked: bool
    mixed_targets: bool


def _build_stamp(
    results: list[dict[str, Any]],
    selection: dict[str, Any] | None,
    expected_head: str | None,
) -> Stamp:
    revisions = [_revision(result) for result in results]
    profiles = {result.get("profile", "unknown") for result in results}
    targets: dict[str, str] = {}
    mismatched_fields: list[str] = []
    for field in REVISION_FIELDS:
        values = {revision[field] for revision in revisions if field in revision}
        if values:
            longest = max(values, key=lambda value: (len(value), value))
            if all(_same_revision(value, longest) for value in values):
                targets[field] = longest
            else:
                mismatched_fields.append(field)

    for field in targets:
        if any(field not in item for item in revisions):
            mismatched_fields.append(f"{field} (missing from some results)")
    if len(profiles) > 1:
        mismatched_fields.append("profile")

    reasons: list[str] = []
    if mismatched_fields:
        reasons.append(
            f"{MIXED_TARGETS} Conflicting fields: {', '.join(mismatched_fields)}."
        )
    if not results:
        reasons.append("NOT_RUN: no result.json artifacts collected.")
    if expected_head is not None and not (
        results
        and any(
            all(
                field in item and _same_revision(item[field], expected_head)
                for item in revisions
            )
            for field in ("avernet_sha", "ocb_sha")
        )
    ):
        reasons.append(
            f"Expected HEAD `{expected_head}` does not match one repository SHA across all artifacts."
        )

    ordered_results = sorted(results, key=lambda item: str(item.get("case_id", "")))
    for result in ordered_results:
        case_id = result.get("case_id", "unknown")
        status = result.get("status", "UNKNOWN")
        if status != "PASS":
            detail = result.get("blocked_reason") or result.get("not_run_reason")
            reasons.append(
                f"`{case_id}` reported `{status}`" + (f" ({detail})" if detail else "")
            )
        if _cleanup_failed(result):
            reasons.append(f"`{case_id}` cleanup failed.")

    simulator_summary = ""
    if selection is not None:
        required, selected, decision, service_api_cases = _selection_fields(selection)
        service_api_results = {
            r.get("case_id") for r in results if r.get("layer") == "service-api"
        }
        missing_service_api = sorted(service_api_cases - service_api_results)
        if missing_service_api:
            reasons.append(
                "Missing mandatory service-api cases: " + ", ".join(missing_service_api)
            )
        if required:
            observed = {
                r.get("case_id") for r in results if r.get("layer") == "simulator"
            }
            missing = sorted(selected - observed)
            simulator_summary = f"**Simulator**: {len(selected & observed)}/{len(selected)} mandatory cases reported ({decision})"
            if not selected:
                reasons.append(
                    "Simulator required but no ready Simulator cases were selected."
                )
            if missing:
                reasons.append(
                    "Missing mandatory Simulator cases: " + ", ".join(missing)
                )
        else:
            simulator_summary = f"**Simulator**: 免跑（原因：{decision}）"
            if not service_api_results and not missing_service_api:
                reasons.append(
                    "No service-api evidence collected for the mandatory full suite."
                )

    verdict = "BLOCKED_FOR_MERGE" if reasons else "PASS"
    passed = sum(r.get("status") == "PASS" for r in results)
    cleanup_failures = sum(_cleanup_failed(r) for r in results)
    head = targets.get("avernet_sha", "unknown")
    lines = [
        f"<!-- e2e-verdict: {verdict} -->",
        "<!-- teamclaw-verification-stamp:v2 -->",
        "### Verification Evidence (PR Self-Prove)",
        "",
        f"- **Verdict**: `{verdict}`",
        f"- **Head SHA**: `avernet@{head}`",
        f"- **Target Profile**: `{', '.join(sorted(profiles)) or 'unknown'}`",
        f"- **Summary**: `{passed}/{len(results)} PASS`"
        + (
            f" · **Residual warning**: `{cleanup_failures}` cleanup failures"
            if cleanup_failures
            else " · Cleanup clean"
        ),
    ]
    for field, label in (("ocb_sha", "OCB SHA"), ("gitlink_sha", "Gitlink SHA")):
        if field in targets:
            lines.append(f"- **{label}**: `{targets[field]}`")
    images = sorted(
        {
            json.dumps(r["meta"]["image_ids"], ensure_ascii=False, sort_keys=True)
            for r in results
            if (r.get("meta") or {}).get("image_ids")
        }
    )
    if images:
        lines.append("- **Image IDs**: " + ", ".join(f"`{image}`" for image in images))
    if simulator_summary:
        lines.append(f"- {simulator_summary}")
        lines.append("- **service-api policy**: full suite required")
    if reasons:
        lines.extend(
            ["", "#### Merge blockers", "", *(f"- {reason}" for reason in reasons)]
        )

    if results:
        lines.extend(
            [
                "",
                "| Case ID | Layer | Business Status | Cleanup Status | Duration (s) | Assertions |",
                "|---|---|---|---|---:|---|",
            ]
        )
    for r in ordered_results:
        assertions = r.get("assertions") or []
        ok_a = sum(1 for a in assertions if a.get("passed"))
        cleanup_st = (
            "FAIL"
            if _cleanup_failed(r)
            else (r.get("cleanup") or {}).get("status", "NOT_NEEDED")
        )
        note = (
            r.get("blocked_reason")
            or r.get("not_run_reason")
            or f"{ok_a}/{len(assertions)} passed"
        )
        lines.append(
            f"| `{r.get('case_id')}` | `{r.get('layer')}` | `{r.get('status')}` | "
            f"`{cleanup_st}` | {r.get('duration_seconds', 0)} | {note} |"
        )
    return Stamp("\n".join(lines) + "\n", bool(reasons), bool(mismatched_fields))


def _case_ids(value: Any) -> set[str]:
    if not isinstance(value, list) or not all(
        isinstance(case, str) and case for case in value
    ):
        raise ValueError("Invalid select-cases JSON: expected a list of case IDs.")
    return set(value)


def _selection_fields(
    selection: dict[str, Any],
) -> tuple[bool, set[str], str, set[str]]:
    if not isinstance(selection, dict):
        raise ValueError("Expected a select-cases JSON object.")
    required = selection.get("simulator_required")
    selected = _case_ids(selection.get("selected_cases"))
    decision = selection.get("decision_reason")
    if (
        not isinstance(required, bool)
        or not isinstance(decision, str)
        or not decision
        or (not required and selected)
    ):
        raise ValueError(
            "Invalid select-cases JSON: inconsistent or missing Simulator decision fields."
        )
    return (
        required,
        selected,
        decision,
        _case_ids(selection.get("ready_service_api_cases", [])),
    )


def render_pr_evidence(
    results: list[dict[str, Any]],
    *,
    selection: dict[str, Any] | None = None,
    expected_head: str | None = None,
) -> str:
    """Format aggregated result.json payloads into a PR Verification Stamp."""
    return _build_stamp(results, selection, expected_head).markdown


def cmd_render_pr_evidence(
    results_dir: Path,
    *,
    selection_file: Path | None = None,
    expected_head: str | None = None,
    strict: bool = False,
) -> int:
    try:
        results = [
            json.loads(file.read_text(encoding="utf-8"))
            for file in sorted(results_dir.rglob("result.json"))
        ]
        selection = None
        if selection_file is not None:
            selection = json.loads(selection_file.read_text(encoding="utf-8"))
            if selection is None:
                raise ValueError("Expected a select-cases JSON object.")
        stamp = _build_stamp(results, selection, expected_head)
    except (OSError, TypeError, ValueError, AttributeError) as exc:
        print(f"Cannot render evidence: {exc}", file=sys.stderr)
        return 1
    print(stamp.markdown, end="")
    if stamp.mixed_targets:
        print(MIXED_TARGETS, file=sys.stderr)
    return int(stamp.mixed_targets or (strict and stamp.blocked))
