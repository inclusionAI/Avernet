from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "apps/backend/scripts/task_design_guard.py"
SPEC = importlib.util.spec_from_file_location("task_design_guard", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
GUARD = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = GUARD
SPEC.loader.exec_module(GUARD)

MANIFEST_PATH = GUARD.DEFAULT_MANIFEST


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
    assert f"python3 -I {GUARD.GUARD_SCRIPT} " in workflow
    assert 'exit "$status"' in workflow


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


if __name__ == "__main__":
    test_pre_push_dispatcher_does_not_run_task_design_guard()
    test_workflow_only_targets_pull_requests_to_dev()
    test_workflow_scope_uses_event_diff_and_includes_guard_controls()
