"""Effective counts prune user exclusions and retain local content before traversal."""
import pytest

from engine.community.plugins import file_count_worker as worker


def tree(root):
    for name in ["workspace/keep/a", "workspace/runs/a", "workspace/runs/b", "workspace/runs2/a",
                 "workspace/skills/skills-local/local/SKILL.md", "workspace/skills-pool/skills-local/new/SKILL.md",
                 "workspace/skills-pool/skills-repo/shared/SKILL.md", "workspace/reports/skills-local-notes/a"]:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("file")
    (root / "workspace/active").symlink_to(root / "workspace/skills-pool/skills-local/new", target_is_directory=True)
    return (root / "workspace/skills/skills-local", root / "workspace/skills-pool/skills-local")


@pytest.mark.parametrize("path", [".", "workspace", "workspace/runs", "workspace/runs2"])
def test_effective_count_prunes_with_main_root_anchoring(tmp_path, path):
    local_roots = tree(tmp_path)
    assert worker.count(str(tmp_path), ".") == 9
    expected = {".": 7, "workspace": 7, "workspace/runs": 0, "workspace/runs2": 1}[path]
    assert worker.count(str(tmp_path), path, paths=("workspace/runs", "workspace/runs/a"),
                        local_roots=local_roots) == expected


def test_excluded_subtree_not_opened_or_enumerated(tmp_path, monkeypatch):
    (tmp_path / "skip").mkdir()
    (tmp_path / "keep").write_text("one")
    original = worker._open_directory

    def forbidden(parent, name):
        assert name != "skip"
        return original(parent, name)

    monkeypatch.setattr(worker, "_open_directory", forbidden)
    assert worker.count(str(tmp_path), ".", paths=("skip",), local_roots=()) == 1
    assert worker.count(str(tmp_path), "skip", paths=("skip",), local_roots=()) == 0


def test_effective_alias_rules_are_logical_and_local_targets_are_included(tmp_path):
    local_roots = tree(tmp_path)
    (tmp_path / "alias").symlink_to(tmp_path / "workspace/runs", target_is_directory=True)
    assert worker.count(str(tmp_path), "alias", paths=("workspace/runs",), local_roots=local_roots) == 2
    assert worker.count(str(tmp_path), "workspace/active", paths=(), local_roots=local_roots) == 1


def test_effective_extra_root_is_unsupported(tmp_path):
    root = tmp_path / "main"
    extra = tmp_path / "extra"
    root.mkdir()
    extra.mkdir()
    with pytest.raises(worker.ScanError, match="unsupported"):
        worker.count(str(root), str(extra), allowed_roots=(root, extra), paths=(), local_roots=())


def test_local_store_symlink_target_is_included_through_other_aliases(tmp_path):
    store = tmp_path / "local-storage"
    store.mkdir()
    (store / "SKILL.md").write_text("local")
    local = tmp_path / "workspace/skills-pool/skills-local"
    local.parent.mkdir(parents=True)
    local.symlink_to(store, target_is_directory=True)
    (tmp_path / "active").symlink_to(store, target_is_directory=True)
    (tmp_path / "keep").write_text("ordinary")
    assert worker.count(str(tmp_path), ".", paths=(), local_roots=(local,)) == 4
