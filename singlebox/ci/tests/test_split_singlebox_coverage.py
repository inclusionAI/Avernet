import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github/workflows"


def test_pr_gate_calls_both_dispatchable_workflows():
    gate = yaml.safe_load((WORKFLOWS / "singlebox-coverage.yml").read_text())["jobs"]
    assert gate["backend"]["uses"] == "./.github/workflows/backend-singlebox.yml"
    assert gate["bcs"]["uses"] == "./.github/workflows/bcs-singlebox.yml"
    for lane in ("backend", "bcs"):
        workflow = yaml.safe_load((WORKFLOWS / f"{lane}-singlebox.yml").read_text())
        events = workflow.get("on", workflow.get(True))
        assert {"workflow_call", "workflow_dispatch"} <= events.keys()
        assert gate[lane]["needs"] == "changes"
        upload = next(step for step in workflow["jobs"]["coverage"]["steps"]
                      if step.get("uses") == "actions/upload-artifact@v4")
        assert upload["with"]["name"] == f"{lane}-singlebox-artifacts-attempt-${{{{ github.run_attempt }}}}"
    assert gate["singlebox-coverage"]["name"] == "Singlebox coverage"
    assert set(gate["singlebox-coverage"]["needs"]) == {"changes", "backend", "bcs"}


@pytest.mark.parametrize(("expected", "changes", "backend", "bcs", "status"), [
    ("true", "success", "success", "success", 0),
    ("true", "success", "success", "failure", 1),
    ("true", "success", "cancelled", "success", 1),
    ("true", "success", "skipped", "success", 1),
    ("false", "success", "skipped", "skipped", 0),
    ("", "failure", "skipped", "skipped", 1),
])
def test_required_gate_rejects_missing_or_failed_lanes(expected, changes, backend, bcs, status):
    jobs = yaml.safe_load((WORKFLOWS / "singlebox-coverage.yml").read_text())["jobs"]
    step = jobs["singlebox-coverage"]["steps"][0]
    result = subprocess.run(
        ["bash", "-ec", step["run"]],
        env={**os.environ, "RUN_SINGLEBOX": expected, "CHANGES_RESULT": changes,
             "BACKEND_RESULT": backend, "BCS_RESULT": bcs},
        capture_output=True,
    )
    assert result.returncode == status, result.stdout + result.stderr


def test_backend_only_runs_real_acceptance_without_bcs_stories(tmp_path):
    fixture = (ROOT / "singlebox/verity/test_singlebox_coverage_gate.sh").read_text()
    fixture = fixture.split("\ntest_default_mode_runs_real_singlebox\n", 1)[0]
    fixture = fixture.replace(
        'ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"',
        f"ROOT={shlex.quote(str(ROOT))}",
    )
    subprocess.run(["bash", "-c", fixture + '\nmake_fake_repo "$1"', "test", str(tmp_path)], check=True)
    result = subprocess.run(
        ["bash", "singlebox/ci/singlebox_coverage.sh", "--backend-only"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path / 'fake-bin'}:{os.environ['PATH']}",
             "PYTHON": sys.executable, "SINGLEBOX_STUB_LOG": str(tmp_path / "singlebox.log"),
             "UV_STUB_LOG": str(tmp_path / "uv.log")},
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    reports = tmp_path / "singlebox/.dependencies/coverage/singlebox/reports"
    summary = json.loads((reports / "summary.json").read_text())
    assert summary["acceptance"]["status"] == "passed"
    assert (reports / "backend-coverage.json").is_file()
    assert (reports / "baas-coverage.json").is_file()
    assert not (tmp_path / "bcs-e2e.log").exists()
    assert not (reports / "bcs").exists()
    assert "bcs" not in summary.get("systems", {})
