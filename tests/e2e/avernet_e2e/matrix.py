"""Recompute source-design coverage without manufacturing runtime acceptance.

Usage: python tests/e2e/avernet_e2e/matrix.py BASELINE OUTPUT --repo-root PATH
The baseline taxonomy and historical observations remain the input authority.
"""

from __future__ import annotations

import argparse
import ast
import copy
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT_E2E = Path(__file__).resolve().parents[1]
if str(ROOT_E2E) not in sys.path:
    sys.path.insert(0, str(ROOT_E2E))

from avernet_e2e.cli import scan_cases  # noqa: E402

RUNTIME_STATUS = "NOT_RUN_PENDING_SIMULATOR"
# Phase-local assertion depth, reviewed against the functions and their helpers.
JOURNEYS = (
    (
        "G1",
        "BACKEND-GOLDEN-MANIFEST-001",
        "R4",
        {"R4C2": "D2", "R4C4": "D3", "R4C5": "D2"},
    ),
    ("G2", "BACKEND-GOLDEN-CAPABILITY-001", "R5", {"R5C4": "D3"}),
    ("G3", "BACKEND-GOLDEN-CONVERSATION-001", "R6", {"R6C4": "D3"}),
    (
        "G4",
        "BAAS-RUNTIME-001",
        "B4",
        {f"B{r}C{c}": "D3" for r in (3, 4) for c in (3, 4, 5)},
    ),
    (
        "G5",
        "BAAS-GOLDEN-POLICY-001",
        "B2",
        {"B2C3": "D3", "B2C4": "D3", "B2C5": "D2", "B5C5": "D3"},
    ),
)


def app_metrics(rows, previous):
    cells = [cell for row in rows for cell in row["cells"]]
    p0 = [cell for cell in cells if cell["applicability"] == "P0"]
    covered = [cell["cell_id"] for cell in p0 if cell["depth"] in ("D2", "D3")]
    result = copy.deepcopy(previous)
    result["p0_true_coverage"] = {
        "numerator": len(covered),
        "denominator": len(p0),
        "percentage": round(100 * len(covered) / len(p0), 4),
        "covered_cells": covered,
        "denominator_cells": [cell["cell_id"] for cell in p0],
    }
    distribution = Counter(
        cell["depth"] for cell in cells if cell["applicability"] != "N/A"
    )
    result["depth_distribution"] = {
        depth: distribution[depth] for depth in ("D0", "D1", "D2", "D3")
    }
    result["depth_distribution"]["N/A"] = sum(
        cell["applicability"] == "N/A" for cell in cells
    )
    # Deliberately preserve unknown current-HEAD acceptance from the baseline.
    return result


def build_after(baseline, repo_root):
    result = copy.deepcopy(baseline)
    discovered = {case.id: case for case in scan_cases(repo_root)}
    cells = {
        cell["cell_id"]: cell
        for app in ("backend", "baas")
        for row in result[app]
        for cell in row["cells"]
    }
    new_cases = []
    for journey_id, case_id, primary_row, upgrades in JOURNEYS:
        case = discovered[case_id]
        if case.state not in ("draft", "ready") or case.layer != "simulator":
            raise ValueError(f"{case_id} must be an active Simulator design")
        tree = ast.parse((repo_root / case.rel_file).read_text())
        function = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == case.func_name
        )
        assertions = [
            ast.unparse(node)
            for node in ast.walk(function)
            if isinstance(node, ast.Assert)
            or (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "expect"
            )
        ]
        if not assertions:
            raise ValueError(f"{case_id} has no business assertions")
        review = dict(
            app=case.app,
            path=case.rel_file,
            line=function.lineno,
            function=case.func_name,
            id=case_id,
            suite=case.suite,
            layer=case.layer,
            state=case.state,
            covers=list(case.covers),
            summary=case.summary,
            primary_row=primary_row,
            assertions=assertions,
            linked_cells=list(upgrades),
            current_head_health="unknown",
            historical_health=[],
            fixture_boundary="HTTP Simulator only; pending live execution",
        )
        result["case_reviews"] = [
            entry for entry in result["case_reviews"] if entry["id"] != case_id
        ] + [review]
        for cell_id, depth in upgrades.items():
            cell = cells[cell_id]
            if case.state == "ready":
                cell["depth"] = max(cell["depth"], depth)
            else:
                cell["draft_depth"] = max(cell.get("draft_depth") or "D0", depth)
            cell["dependency_fidelity"] = "mixed"
            for state in ("draft", "ready"):
                cell["case_ids"][state] = [
                    cid for cid in cell["case_ids"][state] if cid != case_id
                ]
            cell["case_ids"][case.state].append(case_id)
            if case_id not in cell["all_case_ids"]:
                cell["all_case_ids"].append(case_id)
            cell["evidence"] = [
                entry for entry in cell["evidence"] if entry["case_id"] != case_id
            ] + [
                dict(
                    case_id=case_id,
                    path=case.rel_file,
                    line=function.lineno,
                    state=case.state,
                    layer="simulator",
                )
            ]
            cell["reason"] += (
                f"; Stage 1B {case_id}: source assertions {depth}, {RUNTIME_STATUS}"
            )
            if not cell["case_ids"]["draft"]:
                cell["draft_depth"] = None
        # Reconcile all prior references without inventing a lifecycle promotion.
        for cell in cells.values():
            if case_id in cell["all_case_ids"]:
                for state in ("draft", "ready"):
                    cell["case_ids"][state] = [
                        cid for cid in cell["case_ids"][state] if cid != case_id
                    ]
                cell["case_ids"][case.state].append(case_id)
                cell["evidence"] = [
                    {**entry, "state": case.state, "line": function.lineno}
                    if entry["case_id"] == case_id
                    else entry
                    for entry in cell["evidence"]
                ]
        entry = dict(
            case_id=case_id,
            file_path=case.rel_file,
            target_cells=list(upgrades),
            runtime_status=RUNTIME_STATUS,
        )
        entry["state"] = case.state
        new_cases.append(entry)
        journey = next(
            journey
            for journey in result["golden_journeys"]
            if journey["id"] == journey_id
        )
        journey.update(
            new_case_ids=[case_id], file=case.rel_file, runtime_status=RUNTIME_STATUS
        )
    for review in result["case_reviews"]:
        review["linked_cells"] = [
            cell["cell_id"]
            for cell in cells.values()
            if review["id"] in cell["all_case_ids"]
        ]
    for slice_ in result["skill_reference_ownership_slices"]:
        if slice_["reference"] == "local" and slice_["installation_owner"] in (
            "DIRECT",
            "SKILL_SET",
        ):
            slice_["case_ids"].append("BACKEND-GOLDEN-CAPABILITY-001")
            slice_["runtime_invocation_depth"] = "D3"
            slice_["reason"] += (
                "; actual script invocation designed after exclusive owner transition; DEFAULT and simultaneous owners remain uncovered"
            )
    seam = next(seam for seam in result["seams"] if seam["id"] == "S3")
    seam.update(
        source_depth="D3",
        source_linkage="joined",
        reason="Same session/prompt/exact assistant output on both services, file/history retained after restart and a recovery turn; cleanup owned by finally/registry",
    )
    seam["case_ids"].append("BACKEND-GOLDEN-CONVERSATION-001")
    seam["missing"] = [
        "Positive SSE/BCN/WS transport coverage remains absent; this journey uses polling"
    ]
    result["before_metrics"] = copy.deepcopy(baseline["metrics"])
    result["metrics"] = {
        app: app_metrics(result[app], baseline["metrics"][app])
        for app in ("backend", "baas")
    }
    result["metrics"]["seams"] = copy.deepcopy(baseline["metrics"]["seams"])
    result["metrics"]["seams"].update(
        fully_joined_source=2,
        partial_source=1,
        source_formula="source-design joined S2 + S3 / 3 = 2/3; runtime remains unaccepted",
        depth_distribution={"D0": 0, "D1": 0, "D2": 1, "D3": 2},
    )
    for app in ("backend", "baas"):
        designed = copy.deepcopy(result[app])
        for row in designed:
            for cell in row["cells"]:
                cell["depth"] = max(cell["depth"], cell.get("draft_depth") or "D0")
        result["metrics"][app]["including_draft_sensitivity"] = {
            **app_metrics(designed, {})["p0_true_coverage"],
            "note": "Source-design sensitivity includes drafts; it is not runtime acceptance",
        }
    result.setdefault("methodology", {})["stage1b"] = (
        "Explicit phase-local upgrades only; original slice descriptions/top5 research gaps remain baseline notes. See new_cases and limitations for actual scope."
    )
    result["after_metrics"] = copy.deepcopy(result["metrics"])
    result["new_cases"] = new_cases
    result["runtime_status"] = RUNTIME_STATUS
    result["generated_at"] = datetime.now(timezone.utc).isoformat()
    for app in ("backend", "baas"):
        counter = Counter(
            (case.state, case.layer) for case in discovered.values() if case.app == app
        )
        result["inventory_counts"][app] = {
            "ready_simulator": counter["ready", "simulator"],
            "draft_simulator": counter["draft", "simulator"],
            "ready_service_api": counter["ready", "service-api"],
            "total": sum(counter.values()),
        }
    result["inventory_counts"]["registered_total"] = len(discovered)
    result["inventory_counts"]["source_files"] = sum(
        len(list((repo_root / directory).rglob("*.py")))
        for directory in (
            "apps/backend/tests/e2e",
            "apps/baas/tests/e2e",
            "tests/e2e",
        )
    )
    result["limitations"].extend(
        [
            "G1 declares identity only: resources drift and Genome recapture are not claimed.",
            "G2 follows exclusive DIRECT/ordinary SKILL_SET policy; DEFAULT and simultaneous multi-owner preservation cannot be claimed. Negative Skill runtime invocation remains absent.",
            "G4 ready is source readiness conditional on externally seeded tenant/ONLINE live provider template; no seed or provider was created or probed here.",
            "G5 QPM and abort have real HTTP observations designed but no Simulator execution; no SSE/BCN or engine process termination proof.",
        ]
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--repo-root", type=Path, default=Path(__file__).resolve().parents[3]
    )
    args = parser.parse_args()
    result = build_after(json.loads(args.baseline.read_text()), args.repo_root)
    result["revision"]["avernet_sha"] = subprocess.check_output(
        ["git", "-C", str(args.repo_root), "rev-parse", "HEAD"], text=True
    ).strip()
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
