import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github/workflows/singlebox-coverage.yml"
BACKEND_WORKFLOW = REPO_ROOT / ".github/workflows/backend-singlebox.yml"
BCS_WORKFLOW = REPO_ROOT / ".github/workflows/bcs-singlebox.yml"
SETUP_ACTION = REPO_ROOT / ".github/actions/setup-singlebox-coverage/action.yml"


@pytest.mark.parametrize(
    ("coverage", "model_mode", "expected"),
    [("1", "mock", "dev_smoke"), ("1", "manual", "dev"), ("0", "mock", "dev")],
)
def test_bcsfuse_selects_offline_providers_for_mock_coverage(
    tmp_path, coverage, model_mode, expected
):
    env_file = tmp_path / "env/.env.local"
    env_file.parent.mkdir()
    env_file.write_text("export BCSFUSE_PROVIDER_MODE=dev\n", encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-ec",
            """
load_repo_env_file() { if [ -f "$1" ]; then . "$1"; fi; }
source "$1"
bcsfuse_load_env
printenv BCSFUSE_PROVIDER_MODE
""",
            "test",
            str(REPO_ROOT / "singlebox/modules/bcsfuse.sh"),
        ],
        env={
            "PROJECT_ROOT": str(tmp_path),
            "BCSFUSE_RUNTIME_DIR": str(tmp_path),
            "SINGLEBOX_COVERAGE": coverage,
            "SINGLEBOX_MODEL_CONFIG_MODE": model_mode,
        },
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == expected


def test_bcsfuse_setup_initializes_env_path_on_fresh_runner(tmp_path):
    app = tmp_path / "apps/bcsfuse"
    app.mkdir(parents=True)
    template = app / ".env.example"
    template.write_text("export BCSFUSE_PROVIDER_MODE=dev\n", encoding="utf-8")
    runtime = tmp_path / "singlebox/standalone/bcsfuse"
    result = subprocess.run(
        [
            "bash", "-ec",
            """
check_directory_exists() { test -d "$1"; }
check_uv_installed() { return 0; }
uv() { test "$1" = sync; }
log_info() { :; }
log_warn() { :; }
source "$1"
# The launcher applies standalone paths after sourcing the service module.
BCSFUSE_RUNTIME_DIR="$2"
bcsfuse_setup
""",
            "test",
            str(REPO_ROOT / "singlebox/modules/bcsfuse.sh"),
            str(runtime),
        ],
        env={
            "PATH": os.environ["PATH"],
            "BCSFUSE_DIR": str(app),
            "PYPI_INDEX_URL": "https://pypi.org/simple",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (runtime / "env/.env.local").read_text() == template.read_text()


def test_workflow_triggers_bcs_and_runs_canonical_gate():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    backend = BACKEND_WORKFLOW.read_text(encoding="utf-8")
    bcs = BCS_WORKFLOW.read_text(encoding="utf-8")

    assert "apps/bcs" in workflow
    assert "bash singlebox/ci/singlebox_coverage.sh --backend-only" in backend
    assert "verify_singlebox_coverage_artifacts.py --suite backend" in backend
    assert "singlebox/ci/tests/test_singlebox_coverage_workflow.py" in backend
    assert bcs.index("setup bcsfuse bcs_bots") < bcs.index("scripts/e2e_coverage.sh")
    assert "--bcs-line-min 54 --bcs-method-min 48" in bcs
    assert "--suite bcs --reports-dir apps/bcs/target/cov-e2e" in bcs


@pytest.mark.parametrize(
    "changed_path", ["apps/bcsfuse/src/app/tc/providers.py", "rust-toolchain.toml"]
)
def test_relevant_change_runs_singlebox_coverage(tmp_path, changed_path):
    import yaml

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "--initial-branch=dev")
    git("config", "user.name", "CI Test")
    git("config", "user.email", "ci-test@example.com")
    git("commit", "--allow-empty", "-m", "baseline")
    base = git("rev-parse", "HEAD")
    changed = tmp_path / changed_path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("# Singlebox-relevant change\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "change Singlebox input")

    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["changes"]
    detect = next(step["run"] for step in job["steps"] if step.get("id") == "changes")
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-e", "-c", detect],
        cwd=tmp_path,
        check=True,
        env={
            **os.environ,
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_SHA": "HEAD",
            "GITHUB_OUTPUT": str(output),
            "SINGLEBOX_BASE_REF": base,
        },
    )
    assert output.read_text().splitlines() == [f"base-ref={base}", "run=true"]


def test_bcs_coverage_merges_valid_profiles_and_fails_closed_on_aggregate_failure():
    runner = (REPO_ROOT / "apps/bcs/scripts/e2e_coverage.sh").read_text(encoding="utf-8")
    aggregation = runner.split('cov_ignore_regex=', 1)[1]

    # LLVM's default `any` mode lets one truncated companion profile abort the
    # report even when the remaining profiles are valid. `all` preserves the
    # warning, merges readable profiles, and fails when no profile is valid.
    assert aggregation.count("--failure-mode all") == 3
    assert "rm -f \"$summary_json\"" in aggregation
    assert "report_status=0" in aggregation
    assert "FAIL: BCS LLVM coverage aggregation failed" in aggregation
    assert "cov_gate_status=1" in aggregation


def test_workflow_installs_pinned_protoc_without_apt():
    action = SETUP_ACTION.read_text(encoding="utf-8")
    install_step = action.split("- name: Install protoc", 1)[1].split(
        "- name: Show protoc version", 1
    )[0]
    assert "uses: arduino/setup-protoc@v3" in install_step
    assert 'version: "21.12"' in install_step
    assert "repo-token: ${{ inputs.repo-token }}" in install_step
    assert "apt-get" not in install_step
    assert "run: protoc --version" in action


def test_bcs_changed_line_threshold_has_no_branch_waiver():
    import yaml

    workflow = yaml.safe_load(BCS_WORKFLOW.read_text(encoding="utf-8"))
    assert workflow["jobs"]["coverage"]["env"]["BCS_E2E_CHANGED_LINE_MIN"] == "65"


def test_oauth_production_paths_are_not_excluded_from_changed_line_coverage():
    runner = (REPO_ROOT / "apps/bcs/scripts/e2e_coverage.sh").read_text(encoding="utf-8")
    assert "e2e_unreachable_oauth" not in runner
    assert "oauth_skip_regex" not in runner


def test_pushes_use_event_before_and_upload_phase_timings():
    workflow = WORKFLOW.read_text(encoding="utf-8")

    assert "github.event.before" in workflow
    assert "SINGLEBOX_BASE_REF: ${{ github.event_name == 'pull_request' && 'HEAD^1' || (github.event_name == 'push' && github.event.before || 'origin/dev') }}" in workflow
    assert "phase-timings.tsv" in BACKEND_WORKFLOW.read_text(encoding="utf-8")
    assert "git diff --name-only -z \"${base_ref}\" \"${GITHUB_SHA}\"" in workflow
    assert "git diff --name-only \"${SINGLEBOX_BASE_REF}\" --" not in workflow


def test_workflow_excludes_provider_credentials_from_artifacts():
    workflow = BACKEND_WORKFLOW.read_text(encoding="utf-8")
    upload = workflow.split("- name: Upload singlebox artifacts", 1)[1]
    assert "!singlebox/.dependencies/coverage/**/collaboration-repair-provider.json" in upload
    assert "!singlebox/.dependencies/coverage/**/.repair-provider-*" in upload


@pytest.mark.parametrize("workflow", [BACKEND_WORKFLOW, BCS_WORKFLOW])
def test_native_bm25_has_a_ready_qdrant_server(workflow):
    import yaml

    steps = workflow.read_text(encoding="utf-8")
    job = yaml.safe_load(steps)["jobs"]["coverage"]
    qdrant = job.get("services", {}).get("qdrant", {})
    assert qdrant.get("image") == "qdrant/qdrant:v1.20.0"
    assert set(qdrant.get("ports", [])) == {"6333:6333", "6334:6334"}
    env = job.get("env", {})
    assert env.get("QDRANT_MODE") == "server"
    assert env.get("QDRANT_URL") == "http://127.0.0.1:6333"
    assert env.get("QDRANT_GRPC_PORT") == "6334"
    assert "curl --retry 20 --retry-connrefused --retry-delay 1 --fail http://127.0.0.1:6333/readyz" in steps
    template = (REPO_ROOT / "apps/bcsfuse/.env.example").read_text(encoding="utf-8")
    assert 'export QDRANT_MODE="server"' in template
    assert 'export QDRANT_URL="http://127.0.0.1:6333"' in template
    assert 'export QDRANT_GRPC_PORT="6334"' in template


def test_bcsfuse_changes_trigger_singlebox_coverage():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    detection = workflow.split("- name: Detect singlebox-relevant changes vs base", 1)[1]
    detection = detection.split("\n  backend:", 1)[0]
    assert "            apps/bcsfuse \\\n" in detection


def test_singlebox_has_one_cargo_cache_and_excludes_only_rebuildable_dependencies():
    workflow = BACKEND_WORKFLOW.read_text(encoding="utf-8")
    upload = workflow.split("- name: Upload singlebox artifacts", 1)[1]

    action = SETUP_ACTION.read_text(encoding="utf-8")
    assert "~/.cargo/registry" not in action
    assert "~/.cargo/git" not in action
    assert action.count("uses: Swatinem/rust-cache@") == 1
    assert "cache-workspace-crates: false" in action
    assert "cache-bin: false" in action
    assert "save-if: ${{ inputs.save-rust-cache }}" in action
    assert "save-rust-cache: ${{ github.event_name == 'push' }}" in BCS_WORKFLOW.read_text()

    assert "!**/node_modules/**" in upload
    for preserved in (
        "singlebox/.dependencies/logs/**",
        "singlebox/.dependencies/coverage/singlebox/**",
        "singlebox/.dependencies/standalone/**",
        "singlebox/.dependencies/coverage/singlebox/reports/phase-timings.tsv",
        "!singlebox/.dependencies/coverage/**/collaboration-repair-provider.json",
        "!singlebox/.dependencies/coverage/**/.repair-provider-*",
    ):
        assert preserved in upload

    assert "singlebox/ci/tests/test_bcs_panel_asset.py" in workflow
