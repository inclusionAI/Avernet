"""Structure and discovery tests for .github/workflows/e2e-gates.yml."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "e2e-gates.yml"
CLAWWEB_WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "clawweb-ci.yml"


def _load_workflow(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _e2e_steps() -> list[dict]:
    wf = _load_workflow(WORKFLOW_PATH)
    return wf["jobs"]["e2e-gates"]["steps"]


def _find_step(steps: list[dict], *, step_id: str | None = None, name: str | None = None) -> dict:
    for step in steps:
        if step_id is not None and step.get("id") == step_id:
            return step
        if name is not None and step.get("name") == name:
            return step
    raise AssertionError(f"Step not found (id={step_id!r}, name={name!r})")


def _run_detect_step(cwd: Path, output_file: Path) -> dict[str, str]:
    detect_step = _find_step(_e2e_steps(), step_id="e2e_suites")
    env = os.environ.copy()
    env["GITHUB_OUTPUT"] = str(output_file)
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", detect_step["run"]],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.returncode == 0
    parsed: dict[str, str] = {}
    for line in output_file.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            parsed[key] = value
    return parsed


def test_e2e_gates_workflow_preserves_existing_gates_and_wiring() -> None:
    steps = _e2e_steps()
    run_blocks = "\n".join(str(step.get("run", "")) for step in steps)

    for expected in (
        "tests/e2e/cli.py check-map",
        "pytest tests/e2e/ -v",
        "pytest apps/backend/tests/e2e/ -v",
        "pytest apps/baas/tests/e2e/contracts/ -v",
        "tests/e2e/cli.py lint",
        "tests/e2e/cli.py check-base",
        "tests/e2e/cli.py check-openapi-coverage",
        "scripts/check_doc_references.py",
    ):
        assert expected in run_blocks

    clawweb_wf = _load_workflow(CLAWWEB_WORKFLOW_PATH)
    clawweb_node = next(
        step
        for step in clawweb_wf["jobs"]["test"]["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-node@")
    )

    setup_node = _find_step(steps, name="Set up Node for ClawWeb E2E")
    assert setup_node["if"] == "steps.e2e_suites.outputs.needs_clawweb_build == 'true'"
    assert setup_node["uses"] == clawweb_node["uses"]
    assert setup_node["with"] == clawweb_node["with"]

    build_clawweb = _find_step(steps, name="Build ClawWeb for Evolverun service-api E2E")
    assert build_clawweb["if"] == "steps.e2e_suites.outputs.needs_clawweb_build == 'true'"
    assert build_clawweb["working-directory"] == "apps/evolverun/clawweb"
    assert "npm ci --no-audit --no-fund" in build_clawweb["run"]
    assert "npm run ci:build" in build_clawweb["run"]

    evolverun_step = _find_step(steps, name="Run Evolverun E2E suite")
    assert evolverun_step["if"] == "steps.e2e_suites.outputs.has_evolverun_tests == 'true'"
    assert "pytest apps/evolverun/tests/e2e -v" in evolverun_step["run"]

    bcsfuse_step = _find_step(steps, name="Run BCSFuse simulator E2E suite")
    assert bcsfuse_step["if"] == "steps.e2e_suites.outputs.has_bcsfuse_sim_tests == 'true'"
    assert "--confcutdir=apps/bcsfuse/tests/e2e/simulator" in bcsfuse_step["run"]
    assert "apps/bcsfuse/tests/e2e/simulator -v" in bcsfuse_step["run"]


def test_detect_step_outputs_for_current_repo(tmp_path: Path) -> None:
    outputs = _run_detect_step(REPO_ROOT, tmp_path / "github_output.txt")
    assert set(outputs) == {
        "has_evolverun_tests",
        "needs_clawweb_build",
        "has_bcsfuse_sim_tests",
    }
    for value in outputs.values():
        assert value in {"true", "false"}


def _copy_e2e_package(target_root: Path) -> None:
    shutil.copytree(REPO_ROOT / "tests" / "e2e" / "avernet_e2e", target_root / "tests" / "e2e" / "avernet_e2e")


def test_detect_step_matrix(tmp_path: Path) -> None:
    # 1. Empty repo -> all false
    repo = tmp_path / "empty"
    _copy_e2e_package(repo)
    assert _run_detect_step(repo, tmp_path / "out_empty.txt") == {
        "has_evolverun_tests": "false",
        "needs_clawweb_build": "false",
        "has_bcsfuse_sim_tests": "false",
    }

    # 2. Evolverun simulator ready + draft service-api -> no ClawWeb build
    sim_file = repo / "apps" / "evolverun" / "tests" / "e2e" / "test_sim.py"
    sim_file.parent.mkdir(parents=True, exist_ok=True)
    sim_file.write_text(
        'from avernet_e2e import e2e_case\n'
        '@e2e_case(id="EVO-SIM-001", layer="simulator", suite="evo-sim", covers=["x"], state="ready", summary="s")\n'
        'def test_sim(): pass\n'
        '@e2e_case(id="EVO-API-001", layer="service-api", suite="evo-api", covers=["x"], state="draft", summary="s")\n'
        'def test_draft(): pass\n',
        encoding="utf-8",
    )
    assert _run_detect_step(repo, tmp_path / "out_sim.txt") == {
        "has_evolverun_tests": "true",
        "needs_clawweb_build": "false",
        "has_bcsfuse_sim_tests": "false",
    }

    # 3. Evolverun ready service-api + BCSFuse simulator -> both flags true
    ready_file = repo / "apps" / "evolverun" / "tests" / "e2e" / "test_api.py"
    ready_file.write_text(
        'from avernet_e2e import e2e_case\n'
        '@e2e_case(id="EVO-API-002", layer="service-api", suite="evo-api", covers=["x"], state="ready", summary="s")\n'
        'def test_ready(): pass\n',
        encoding="utf-8",
    )
    bcsfuse_file = repo / "apps" / "bcsfuse" / "tests" / "e2e" / "simulator" / "test_fuse_sim.py"
    bcsfuse_file.parent.mkdir(parents=True, exist_ok=True)
    bcsfuse_file.write_text("def test_fuse(): pass\n", encoding="utf-8")
    assert _run_detect_step(repo, tmp_path / "out_ready.txt") == {
        "has_evolverun_tests": "true",
        "needs_clawweb_build": "true",
        "has_bcsfuse_sim_tests": "true",
    }
