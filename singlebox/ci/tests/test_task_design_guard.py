from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "singlebox/ci/task_design_guard.py"
SPEC = importlib.util.spec_from_file_location("task_design_guard", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
GUARD = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GUARD
SPEC.loader.exec_module(GUARD)

QUALIFIED_CLASS = "agentclaw.community.core.task.task_runner.task_runner.TaskRunner"
SOURCE_PATH = "apps/backend/src/agentclaw/community/core/task/task_runner/task_runner.py"
MANIFEST_PATH = "singlebox/ci/task_design_guard.json"
PROTECTED = GUARD.ProtectedClass(
    package="agentclaw.community.core.task.task_runner",
    qualified_name=QUALIFIED_CLASS,
    module="agentclaw.community.core.task.task_runner.task_runner",
    name="TaskRunner",
    methods=("__init__", "set_delivery", "start_run"),
    source_path=SOURCE_PATH,
)

BASE_SOURCE = """\
@class_decorator
class TaskRunner(BaseRunner):
    _DELIVER_CONCURRENCY: int = 8

    def __init__(self, graph, execution_backend=None) -> None:
        self._graph = graph

    def set_delivery(self, mode: str, port: DeliveryPort) -> None:
        self._deliveries[mode] = port

    async def start_run(self, nodes: list[TaskNode]) -> list[bool]:
        return [True for _node in nodes]

    def query_status(self, task_id: str) -> Status:
        return self._graph.status(task_id)
"""


def _rules(head_source: str) -> set[str]:
    result = GUARD.compare_class_sources(BASE_SOURCE, head_source, PROTECTED)
    return {violation.rule for violation in result.violations}


def test_method_body_and_docstring_changes_are_allowed() -> None:
    head = BASE_SOURCE.replace(
        "        self._graph = graph\n",
        '        """Updated constructor docs."""\n        self._graph = normalize(graph)\n',
    ).replace(
        "        return [True for _node in nodes]\n",
        "        results = await deliver(nodes)\n        return list(results)\n",
    )

    result = GUARD.compare_class_sources(BASE_SOURCE, head, PROTECTED)

    assert result == GUARD.Comparison((), ())


@pytest.mark.parametrize(
    ("head_source", "expected_rule"),
    [
        (BASE_SOURCE.replace("BaseRunner", "OtherBase"), "TRG002"),
        (BASE_SOURCE.replace("@class_decorator", "@replacement_decorator"), "TRG003"),
        (BASE_SOURCE.replace("= 8", "= 16"), "TRG004"),
        (
            BASE_SOURCE.replace(
                "    def query_status",
                "    def _new_helper(self) -> None:\n        pass\n\n    def query_status",
            ),
            "TRG005",
        ),
        (
            BASE_SOURCE.replace(
                "    def query_status",
                "    def __new_hook__(self) -> None:\n        pass\n\n    def query_status",
            ),
            "TRG005",
        ),
        (BASE_SOURCE.replace("class TaskRunner", "class RenamedTaskRunner"), "TRG001"),
    ],
)
def test_protected_class_structure_changes_are_detected(
    head_source: str, expected_rule: str
) -> None:
    assert expected_rule in _rules(head_source)


@pytest.mark.parametrize(
    ("old", "new", "expected_rule"),
    [
        ("async def start_run", "def start_run", "TRG102"),
        (
            "async def start_run(self, nodes: list[TaskNode])",
            "async def start_run(self, tasks: list[TaskNode])",
            "TRG104",
        ),
        (
            "async def start_run(self, nodes: list[TaskNode])",
            "async def start_run(self, nodes: tuple[TaskNode, ...])",
            "TRG104",
        ),
        (
            "async def start_run(self, nodes: list[TaskNode])",
            "async def start_run(self, nodes: list[TaskNode] = [])",
            "TRG104",
        ),
        ("-> list[bool]", "-> tuple[bool, ...]", "TRG105"),
        (
            "    async def start_run",
            "    @protected_method\n    async def start_run",
            "TRG103",
        ),
    ],
)
def test_protected_method_interface_changes_are_detected(
    old: str, new: str, expected_rule: str
) -> None:
    assert expected_rule in _rules(BASE_SOURCE.replace(old, new))


def test_removed_protected_method_is_detected() -> None:
    start = BASE_SOURCE.index("    def set_delivery")
    end = BASE_SOURCE.index("    async def start_run")
    head = BASE_SOURCE[:start] + BASE_SOURCE[end:]

    assert "TRG101" in _rules(head)


def test_protected_symbol_missing_from_base_is_reported() -> None:
    result = GUARD.compare_class_sources(
        "class SomethingElse:\n    pass\n", BASE_SOURCE, PROTECTED
    )

    assert result.violations == ()
    assert "absent from the base revision" in result.warnings[0]


def test_repository_manifest_resolves_current_task_runner() -> None:
    protected_classes = GUARD.load_manifest(
        (REPO_ROOT / MANIFEST_PATH).read_text(encoding="utf-8")
    )
    protected = protected_classes[0]
    source = (REPO_ROOT / protected.source_path).read_text(encoding="utf-8")

    result = GUARD.compare_class_sources(source, source, protected)

    assert protected.qualified_name == QUALIFIED_CLASS
    assert protected.methods == ("__init__", "set_delivery", "start_run")
    assert result == GUARD.Comparison((), ())


def test_protected_files_have_review_owners() -> None:
    lines = (REPO_ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8").splitlines()
    for path in (GUARD.PROTECTED_CONTROL_PATHS - {GUARD.GUARD_SPEC}) | {SOURCE_PATH}:
        assert any(line.startswith(f"/{path} @") for line in lines)


def _git(repository: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write(repository: Path, relative_path: str, content: str) -> None:
    path = repository / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _manifest() -> str:
    return json.dumps(
        {
            "version": 1,
            "packages": [
                {
                    "package": "agentclaw.community.core.task.task_runner",
                    "classes": [
                        {
                            "class": QUALIFIED_CLASS,
                            "methods": ["__init__", "set_delivery", "start_run"],
                        }
                    ],
                }
            ],
        }
    )


def _repository(
    tmp_path: Path,
    *,
    base_source: str = BASE_SOURCE,
) -> tuple[Path, str]:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "--initial-branch", "dev")
    _git(repository, "config", "user.name", "Guard Test")
    _git(repository, "config", "user.email", "guard-test@example.com")
    _write(repository, SOURCE_PATH, base_source)
    _write(repository, MANIFEST_PATH, _manifest())
    _git(repository, "add", ".")
    _git(repository, "commit", "-m", "baseline")
    return repository, _git(repository, "rev-parse", "HEAD")


def _commit(repository: Path, path: str, content: str, message: str) -> None:
    _write(repository, path, content)
    _git(repository, "add", path)
    _git(repository, "commit", "-m", message)


def _run_guard(repository: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--base", base, "--head", "HEAD"],
        cwd=repository,
        check=False,
        capture_output=True,
        text=True,
    )


def test_structural_changes_are_advisory(tmp_path: Path) -> None:
    repository, base = _repository(tmp_path)
    _commit(repository, SOURCE_PATH, BASE_SOURCE.replace("nodes:", "tasks:"), "rename")
    result = _run_guard(repository, base)
    assert result.returncode == 0
    assert "::warning" in result.stdout and "TRG104" in result.stdout


def test_head_syntax_error_is_a_blocking_policy_failure(tmp_path: Path) -> None:
    repository, base = _repository(tmp_path)
    _commit(repository, SOURCE_PATH, "class TaskRunner(:\n", "break protected source")
    result = _run_guard(repository, base)
    assert result.returncode == 1
    assert "::error" in result.stdout and "TRG901" in result.stdout


def test_trusted_base_syntax_error_returns_degraded_status(tmp_path: Path) -> None:
    repository, base = _repository(tmp_path, base_source="class TaskRunner(:\n")
    _commit(repository, SOURCE_PATH, "class TaskRunner(:\n# still invalid\n", "change")

    result = _run_guard(repository, base)

    assert result.returncode == 2
    assert "design guard degraded" in result.stderr


def test_guard_ignores_uncommitted_structural_change(tmp_path: Path) -> None:
    repository, base = _repository(tmp_path)
    _commit(repository, "README.md", "committed unrelated change\n", "unrelated")
    _write(
        repository,
        SOURCE_PATH,
        BASE_SOURCE.replace("nodes: list[TaskNode]", "tasks: list[TaskNode]"),
    )

    result = _run_guard(repository, base)

    assert result.returncode == 0
    assert "no protected source changes" in result.stdout


def test_pre_push_dispatcher_does_not_run_task_design_guard() -> None:
    dispatcher = (REPO_ROOT / "devops/hook/pre_push.sh").read_text(encoding="utf-8")

    assert "task_design_guard.py" not in dispatcher


def test_workflow_only_targets_pull_requests_to_dev() -> None:
    workflow = (REPO_ROOT / ".github/workflows/task-design-guard.yml").read_text(
        encoding="utf-8"
    )

    assert "  pull_request:" in workflow and "      - dev" in workflow
    assert "name: TaskRunner design guard" in workflow
    assert "contents: read" in workflow and "persist-credentials: false" in workflow
    for forbidden in (
        "pull_request_target",
        "paths:",
        "statuses:",
        "createCommitStatus",
        "--actor",
    ):
        assert forbidden not in workflow
    assert 'exit "$status"' in workflow


def test_pr_diff_ignores_base_only_changes_and_keeps_renamed_source(
    tmp_path: Path,
) -> None:
    repository, base = _repository(tmp_path)
    _commit(repository, MANIFEST_PATH, _manifest() + "\n", "base only")
    _git(repository, "checkout", "-b", "feature", base)
    _git(repository, "mv", SOURCE_PATH, "moved.py")
    _git(repository, "commit", "-m", "move protected source")
    assert GUARD.changed_files(repository, "dev", "HEAD") == {SOURCE_PATH, "moved.py"}


def test_workflow_scope_uses_event_diff_and_includes_guard_controls() -> None:
    workflow = (REPO_ROOT / ".github/workflows/task-design-guard.yml").read_text(
        encoding="utf-8"
    )
    assert workflow.count("if: steps.scope.outputs.unrelated != 'true'") == 2
    assert "No TaskRunner or guard changes" in workflow
    script = workflow.split("script: |\n", 1)[1].split("\n      #", 1)[0]
    protected = GUARD.load_manifest(
        (REPO_ROOT / MANIFEST_PATH).read_text(encoding="utf-8")
    )
    names = sorted(
        GUARD.PROTECTED_CONTROL_PATHS | {item.source_path for item in protected}
    )
    harness = (
        """
    const assert = require('node:assert/strict');
    const context = {repo: {}};
    const check = async (github, core) => {
    """
        + script
        + """
    };
    async function run(files, skip) {
      let skipped = false;
      const repos = {
        compareCommitsWithBasehead: async ({basehead}) => {
          assert.equal(basehead, 'base...head');
          if (files === null) throw Error('unavailable');
          return {data: {files}};
        },
      };
      await check({rest: {repos}}, {
        info() {}, warning() {}, setOutput(k,v) { skipped = k === 'unrelated' && v === 'true'; },
      });
      assert.equal(skipped, skip);
    }
    (async () => {
      process.env.BASE_SHA = 'base'; process.env.HEAD_SHA = 'head';
      const docs = {filename: 'README.md'};
      await run([docs], true);
      await run(Array(300).fill(docs), false);
      await run(undefined, false);
      await run(null, false);
      for (const filename of JSON.parse(process.argv[1])) {
        await run([docs, {filename}], false);
        await run([{...docs, previous_filename: filename}], false);
      }
    })().catch(e => { console.error(e); process.exitCode = 1; });
    """
    )
    subprocess.run(["node", "-e", harness, json.dumps(names)], check=True)


@pytest.mark.parametrize("path", sorted(GUARD.PROTECTED_CONTROL_PATHS))
def test_control_changes_reported_with_source_findings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: str,
) -> None:
    repo, base = _repository(tmp_path)
    monkeypatch.chdir(repo)
    _commit(repo, path, "changed", "change policy")
    args = ["--base", base, "--head", "HEAD"]
    assert GUARD.main(args) == 0
    assert f"Guard policy changed: {path}" in capsys.readouterr().out
    _git(repo, "rm", SOURCE_PATH)
    _git(repo, "commit", "-m", "remove protected source")
    assert GUARD.main(args) == 0
    log = capsys.readouterr().out
    assert "TRG001" in log and "Guard policy changed" in log
    _commit(repo, SOURCE_PATH, "class TaskRunner(:", "invalid syntax")
    assert GUARD.main(args) == 1
    assert "TRG901" in capsys.readouterr().out


def test_method_body_only_has_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, base = _repository(tmp_path)
    monkeypatch.chdir(repo)
    _commit(repo, SOURCE_PATH, BASE_SOURCE + "\n# comment", "comment")
    assert GUARD.main(["--base", base, "--head", "HEAD"]) == 0
    assert "::warning" not in capsys.readouterr().out
