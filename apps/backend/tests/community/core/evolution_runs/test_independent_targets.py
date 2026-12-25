"""Host-side checks use actual diff contents even for a hand-crafted candidate."""

import hashlib
import json

import pytest
from agentclaw.community.core.evolution_runs.control.protocols import Rejected
from agentclaw.community.core.evolution_runs.control.snapshots import resolve_job
from agentclaw.community.core.evolution_runs.mount_outputs import (
    verify_mounted_strategy_output,
)
from avernet_evolution.core.evolution_strategy.models import RepoMutationScope

SCOPE = RepoMutationScope(
    allowlist=("support:docs/**", "support:skills/*.md"), independent=True
)


def diff(path):
    return f"diff --git a/{path} b/{path}\nindex abcd..1234 100644\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new\n"


@pytest.mark.parametrize(
    "fault",
    [
        "undeclared",
        "outside",
        "other",
        "extra",
        "header",
        "rename",
        "symlink",
        "wrong_base",
        "empty",
        "hidden_empty",
        "outside_empty",
        None,
    ],
)
def test_settle_actual_diff(tmp_path, fault):
    path = "docs/复盘.md"
    text = diff(path)
    item = {
        "repo": "support",
        "base_sha": "a" * 40,
        "rationale": "why",
        "evidence": [],
        "diff_file": "edit.diff",
        "changed_paths": [path],
    }
    if fault in ("empty", "hidden_empty", "outside_empty"):
        name = "private/empty" if fault == "outside_empty" else "docs/empty"
        text += f"diff --git a/{name} b/{name}\nnew file mode 100644\nindex 0000000..e69de29\n"
        if fault != "hidden_empty":
            item["changed_paths"].append(name)
    if fault == "undeclared":
        text = diff("private/file")
    if fault == "outside":
        text = diff("private/file")
        item["changed_paths"] = ["private/file"]
    if fault == "other":
        item["repo"] = "unknown"
    if fault == "extra":
        text += diff("private/file")
    if fault == "header":
        text = text.replace("+++ b/" + path, "+++ b/private/file")
    if fault == "rename":
        text = text.replace(
            "index abcd..1234 100644", "rename from private/file\nrename to " + path
        )
    if fault == "symlink":
        text = text.replace("100644", "120000")
    if fault == "wrong_base":
        item["base_sha"] = "b" * 40
    files = {}
    (tmp_path / "candidate").mkdir()
    for name, data in [
        ("edit.diff", text),
        ("candidate/repo_patches.json", json.dumps({"patches": [item]})),
    ]:
        (tmp_path / name).write_bytes(data.encode())
        files[name] = "sha256:" + hashlib.sha256(data.encode()).hexdigest()
    result = {
        "io_mode": "mount_v1",
        "run_id": "run",
        "ref": "test",
        "status": "completed",
        "candidate": {"kind": "repo_patch"},
        "files": files,
    }
    (tmp_path / "result.json").write_text(json.dumps(result))

    def verify():
        return verify_mounted_strategy_output(
            tmp_path,
            expected_run_id="run",
            expected_ref="test",
            frozen_repo_shas={"support": "a" * 40},
            repo_scope=SCOPE,
        )

    if fault not in (None, "empty"):
        with pytest.raises(ValueError):
            verify()
    else:
        assert verify()["repo_patches"][0].changed_paths == tuple(item["changed_paths"])


def test_scope_segments():
    assert SCOPE.permits("support", "docs/sub/readme.md")
    assert SCOPE.permits("support", "skills/guide.md")
    for name in (
        "skills/nested/file.md",
        "docs/.git/config",
        "docs//double",
        "docs/./file",
        "docs2/file",
    ):
        assert not SCOPE.permits("support", name)
    assert not SCOPE.permits("other", "docs/readme.md")


@pytest.mark.parametrize("fault", ["missing", "wrong", "extra", "receipt", None])
def test_independent_receipt(fault):
    from types import SimpleNamespace
    from unittest.mock import Mock

    source = {
        "targets": [
            {
                "name": "alpha",
                "repository": "https://git.example.org/a/b.git",
                "ref": "a" * 40,
            }
        ]
    }
    req = {"run_id": "run", "source": source, "deadline": 10}
    pins = {"alpha": "a" * 40}
    if fault == "missing":
        pins = {}
    if fault == "wrong":
        pins = {"alpha": "b" * 40}
    if fault == "extra":
        pins["other"] = "c" * 40
    if fault == "receipt":
        req["source"] = {"targets": []}
    store = Mock()
    store.read_bytes.side_effect = [
        None,
        json.dumps({"request": req, "status": "ready", "pins": pins}).encode(),
    ]

    def resolve():
        return resolve_job(
            store,
            SimpleNamespace(run_id="run"),
            {"environment": "test", "snapshot_request": source},
            10,
            1,
        )

    if fault:
        with pytest.raises(Rejected):
            resolve()
    else:
        assert resolve() == (["alpha=" + "a" * 40], 10)


@pytest.mark.parametrize("action", ["new", "deleted"])
def test_empty_file_diff_counts_each_path_and_rejects_truncated_edits(action):
    from agentclaw.community.core.evolution_runs.mount_outputs import _diff_paths

    path = "docs/__init__.py"
    header = f"diff --git a/{path} b/{path}\n{action} file mode 100644\n"
    index = "0000000..e69de29" if action == "new" else "e69de29..0000000"
    empty = header + f"index {index}\n"
    other = diff("docs/other.md")
    assert (
        _diff_paths(empty + other)
        == _diff_paths(other + empty)
        == {path, "docs/other.md"}
    )
    for invalid in (
        header,
        empty.replace("e69de29", "abcdef0"),
        empty + empty,
        empty + "Binary files differ\n",
        empty.replace("100644", "120000"),
    ):
        with pytest.raises(ValueError):
            _diff_paths(invalid)
