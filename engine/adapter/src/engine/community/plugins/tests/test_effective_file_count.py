"""Effective counts prune user exclusions and retain local content before traversal."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import threading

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
    expected = {".": 6, "workspace": 6, "workspace/runs": 0, "workspace/runs2": 1}[path]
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


@pytest.mark.parametrize("path,ignored,expected", [
    ("workspace", (), (3, 2)),
    ("workspace/skills/skills-repo", (), (0, 0)),
    ("workspace/skills/skills-repo/shared", (), (0, 0)),
    ("workspace/skills-pool/skill-center", (), (0, 0)),
    ("workspace/skills/activated-shared", (), (0, 0)),
    ("workspace/skills/activated-local", (), (0, 0)),
    ("workspace/skills/activated-local/absent", (), (0, 0)),
    ("workspace/skills/missing", (), (0, 0)),
    ("workspace/skills-pool/skills-local", (), (1, 1)),
    ("workspace", ("workspace/skills-pool/skills-local",), (2, 1)),
    ("workspace", ("workspace/skills/activated-local",), (3, 2)),
    ("workspace", ("workspace/skills",), (2, 1)),
    ("workspace", ("workspace",), (0, 0)),
])
def test_effective_default_skill_scope_and_explicit_rules(tmp_path, path, ignored, expected):
    legacy = tmp_path / "workspace/skills/skills-local"
    pool = tmp_path / "workspace/skills-pool/skills-local"
    repo = tmp_path / "workspace/skills/skills-repo/shared"
    center = tmp_path / "workspace/skills-pool/skill-center"
    for directory in (legacy, pool, repo, center):
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text("one")
    (tmp_path / "workspace/ordinary.md").write_text("ordinary")
    (legacy.parent / "activated-local").symlink_to(pool, target_is_directory=True)
    (legacy.parent / "activated-shared").symlink_to(repo, target_is_directory=True)
    assert worker.count(str(tmp_path), "workspace", local_roots=(legacy, pool)) == 7
    progress = worker.Progress()
    assert worker.count(str(tmp_path), path, paths=ignored, local_roots=(legacy, pool), progress=progress) == expected[0]
    assert (progress.total, progress.skills_local_total) == expected


def test_default_nonlocal_skills_never_enumerate_their_subtrees(tmp_path, monkeypatch):
    local_roots = tree(tmp_path)
    shared = tmp_path / "workspace/skills-pool/skills-repo"
    (tmp_path / "workspace/skills/activated-shared").symlink_to(shared, target_is_directory=True)
    forbidden = {(shared.stat().st_dev, shared.stat().st_ino)}
    real_scandir = worker.os.scandir

    def scandir(directory):
        metadata = os.fstat(directory)
        assert (metadata.st_dev, metadata.st_ino) not in forbidden, "nonlocal skill content was enumerated"
        return real_scandir(directory)

    monkeypatch.setattr(worker.os, "scandir", scandir)
    skipped = {}
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=local_roots, skipped=skipped) == 8
    assert skipped["non_local_skills"] == 2


def test_default_scope_does_not_filter_physical_local_store_neighbours(tmp_path):
    store = tmp_path / "ordinary-content"
    store.mkdir()
    (store / "SKILL.md").write_text("local")
    (tmp_path / "ordinary.md").write_text("ordinary")
    local = tmp_path / "workspace/skills-pool/skills-local"
    local.parent.mkdir(parents=True)
    local.symlink_to(store, target_is_directory=True)
    active = tmp_path / "workspace/skills/active"
    active.parent.mkdir()
    active.symlink_to(store, target_is_directory=True)
    progress = worker.Progress()
    legacy = active.parent / "skills-local"
    assert worker.count(str(tmp_path), ".", paths=(), local_roots=(local, legacy), progress=progress) == 3
    assert progress.skills_local_total == 2


def test_empty_local_store_still_filters_nonlocal_skills(tmp_path):
    local = tmp_path / "workspace/skills/skills-local"
    repo = local.parent / "skills-repo"
    repo.mkdir(parents=True)
    (repo / "shared.md").write_text("shared")
    (tmp_path / "workspace/ordinary.md").write_text("ordinary")
    ordinary = tmp_path / "workspace/reports/skills-local"
    ordinary.parent.mkdir()
    ordinary.write_text("ordinary filename")
    progress = worker.Progress()
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=(local,), progress=progress) == 2
    assert progress.skills_local_total == 0


def test_skill_filter_retains_local_internal_links_but_skips_flat_activation(tmp_path):
    local = tmp_path / "workspace/skills-pool/skills-local"
    shared = tmp_path / "workspace/skills/skills-repo"
    local.mkdir(parents=True)
    shared.mkdir(parents=True)
    (shared / "SHARED.md").write_text("shared")
    (local / "outward").symlink_to(shared, target_is_directory=True)
    active = shared.parent / "active-local"
    active.symlink_to(local, target_is_directory=True)
    (shared.parent / "second-local").symlink_to(active, target_is_directory=True)
    progress = worker.Progress()
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=(local, shared.parent / "skills-local"), progress=progress) == 1
    assert progress.skills_local_total == 1


def test_flat_activation_links_are_skipped_without_resolution(tmp_path, monkeypatch):
    local = tmp_path / "workspace/skills/skills-local"
    local.parent.mkdir(parents=True)
    (local.parent / "dangling").symlink_to(local.parent / "missing")
    (local.parent / "loop").symlink_to(local.parent / "loop")
    (local.parent / "outside").symlink_to(tmp_path.parent)
    original = worker._resolve

    def resolve(path, *args, **kwargs):
        assert path.name not in {"dangling", "loop", "outside"}, "flat alias was resolved"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(worker, "_resolve", resolve)
    (tmp_path / "workspace/ordinary.md").write_text("ordinary")
    skipped = {}
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=(local,), skipped=skipped) == 1
    assert skipped == {"non_local_skills": 3}


def test_standard_local_bridges_keep_internal_links_without_physical_deduplication(tmp_path):
    local = tmp_path / "workspace/skills/skills-local"
    local.mkdir(parents=True)
    (local / "SKILL.md").write_text("local")
    (local / "internal-link").symlink_to(local / "SKILL.md")
    pool = tmp_path / "workspace/skills-pool/skills-local"
    pool.parent.mkdir()
    pool.symlink_to(local, target_is_directory=True)
    (local.parent / "activated").symlink_to(local, target_is_directory=True)
    progress = worker.Progress()
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=(local, pool), progress=progress) == 4
    assert progress.skills_local_total == 4
    assert worker.count(str(tmp_path), "workspace", local_roots=(local, pool)) == 6


def test_local_bridge_to_skill_container_does_not_admit_its_flat_children(tmp_path):
    local = tmp_path / "workspace/skills/skills-local"
    local.parent.mkdir(parents=True)
    local.symlink_to(local.parent, target_is_directory=True)
    (local.parent / "shared.md").write_text("shared")
    (tmp_path / "workspace/ordinary.md").write_text("ordinary")
    progress = worker.Progress()
    assert worker.count(str(tmp_path), "workspace", paths=(), local_roots=(local,), progress=progress) == 1
    assert progress.skills_local_total == 0


@pytest.mark.parametrize("path,error", [
    ("workspace/skills/../invalid", "path_forbidden"),
    ("/outside-skill-root/skills/active", "path_forbidden"),
    ("workspace/missing", "path_not_found"),
    ("workspace/skills/skills-local", "path_not_found"),
])
def test_default_skill_filter_preserves_input_and_ordinary_missing_errors(tmp_path, path, error):
    local = tmp_path / "workspace/skills/skills-local"
    local.parent.mkdir(parents=True)
    with pytest.raises(worker.ScanError, match=error):
        worker.count(str(tmp_path), path, paths=(), local_roots=(local,))


@contextmanager
def _probed_entries(real_scandir, directory, probe):
    class Entry:
        def __init__(self, entry):
            self.entry, self.name = entry, entry.name

        def stat(self, *, follow_symlinks):
            probe(self.entry, directory)
            return self.entry.stat(follow_symlinks=follow_symlinks)

    with real_scandir(directory) as entries:
        yield iter(Entry(entry) for entry in sorted(entries, key=lambda entry: entry.name))


@pytest.mark.parametrize("effective", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_metadata_parallelism_is_bounded_and_progress_has_one_writer(tmp_path, monkeypatch, effective, nested):
    for index in range(16):
        target = tmp_path / str(index // 4) / str(index) if nested else tmp_path / str(index)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("file")
    coordinator = threading.current_thread()
    barrier = threading.Barrier(4)
    lock = threading.Lock()
    active = peak = 0
    readers, writers = set(), set()

    def probe(entry, directory):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
            readers.add(threading.current_thread())
        try:
            if effective:
                try:
                    barrier.wait(timeout=1)
                except threading.BrokenBarrierError:
                    pass
        finally:
            with lock:
                active -= 1

    class Progress(worker.Progress):
        def publish(self, state=0):
            writers.add(threading.current_thread())
            super().publish(state)

    real_scandir = worker.os.scandir
    monkeypatch.setattr(worker.os, "scandir", lambda fd: _probed_entries(real_scandir, fd, probe))
    progress = Progress()
    assert worker.count(str(tmp_path), ".", paths=() if effective else None,
                        local_roots=(tmp_path,), progress=progress) == 16
    assert progress.total == progress.skills_local_total == 16
    assert peak == (4 if effective else 1)
    assert writers == {coordinator}
    assert len(readers) == (4 if effective else 1)
    assert (coordinator not in readers) is effective


@pytest.mark.parametrize("error_name", ["a", "b"])
@pytest.mark.parametrize("error,code", [(PermissionError, "permission_denied"),
                                        (FileNotFoundError, "directory_changed"),
                                        (OSError, "scan_failed")])
def test_effective_metadata_error_drains_before_directory_close(tmp_path, monkeypatch, error_name, error, code):
    nested = tmp_path / "nested"
    nested.mkdir()
    for name in ("a", "b"):
        (nested / name).write_text("file")
    entered, release, reading = threading.Event(), threading.Event(), threading.Event()
    observed_error, child_closed = threading.Event(), threading.Event()
    real_scandir, real_close = worker.os.scandir, worker.os.close
    blocked_fd, prematurely_closed = [], []

    def close(directory):
        if directory in blocked_fd:
            child_closed.set()
            if reading.is_set():
                prematurely_closed.append(directory)
        real_close(directory)

    class Progress(worker.Progress):
        def publish(self, state=0):
            super().publish(state)
            if state >= 2:
                observed_error.set()

    def probe(entry, directory):
        if entry.name == "nested":
            return
        if entry.name == error_name:
            entered.wait(timeout=2)
            raise error("private error detail")
        blocked_fd.append(directory)
        reading.set()
        entered.set()
        try:
            assert release.wait(timeout=5)
            os.fstat(directory)
        finally:
            reading.clear()

    monkeypatch.setattr(worker.os, "close", close)
    monkeypatch.setattr(worker.os, "scandir", lambda fd: _probed_entries(real_scandir, fd, probe))
    with ThreadPoolExecutor(max_workers=1) as caller:
        result = caller.submit(worker.count, str(tmp_path), ".", paths=(), progress=Progress())
        try:
            assert entered.wait(timeout=3)
            assert observed_error.wait(timeout=3)
            assert not child_closed.wait(timeout=.1)
            assert not result.done()
            os.fstat(blocked_fd[0])
        finally:
            release.set()
        with pytest.raises(worker.ScanError, match=code):
            result.result(timeout=3)
    assert not prematurely_closed


def test_effective_exclusions_are_filtered_before_metadata_submission(tmp_path, monkeypatch):
    (tmp_path / "skip").mkdir()
    (tmp_path / "keep").write_text("file")
    real_scandir = worker.os.scandir

    def probe(entry, directory):
        assert entry.name != "skip", "excluded metadata must not be read"

    monkeypatch.setattr(worker.os, "scandir", lambda fd: _probed_entries(real_scandir, fd, probe))
    assert worker.count(str(tmp_path), ".", paths=("skip",)) == 1
