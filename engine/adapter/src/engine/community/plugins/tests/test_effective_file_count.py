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


@contextmanager
def _probed_entries(real_scandir, directory, probe):
    class Entry:
        def __init__(self, entry):
            self.entry, self.name = entry, entry.name

        def is_file(self, *, follow_symlinks):
            probe(self.entry, directory)
            return self.entry.is_file(follow_symlinks=follow_symlinks)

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


@pytest.mark.parametrize("effective", [False, True])
@pytest.mark.parametrize("unknown_type", [False, True])
def test_regular_files_avoid_redundant_stat_only_in_effective_mode(tmp_path, monkeypatch, effective, unknown_type):
    # Restoring unconditional stat makes the known-type effective case fail.
    (tmp_path / "file").write_text("one")
    real_scandir = worker.os.scandir
    calls = []

    class Entry:
        name = "file"

        def __init__(self, entry):
            self.entry = entry

        def is_file(self, *, follow_symlinks):
            assert follow_symlinks is False
            if unknown_type:
                # Model DirEntry's DT_UNKNOWN lstat fallback before returning the type.
                calls.append("type_fallback")
                self.entry.stat(follow_symlinks=False)
            return self.entry.is_file(follow_symlinks=False)

        def stat(self, *, follow_symlinks):
            assert follow_symlinks is False
            calls.append("explicit_stat")
            return self.entry.stat(follow_symlinks=False)

    @contextmanager
    def scan(fd):
        with real_scandir(fd) as entries:
            yield iter(Entry(entry) for entry in entries)

    monkeypatch.setattr(worker.os, "scandir", scan)
    progress = worker.Progress()
    assert worker.count(str(tmp_path), ".", paths=() if effective else None,
                        local_roots=(tmp_path,), progress=progress) == 1
    assert progress.total == progress.skills_local_total == 1
    expected = (["type_fallback"] if unknown_type else []) if effective else ["explicit_stat"]
    assert calls == expected


def test_effective_fast_type_check_does_not_follow_links_or_skip_special_entries(tmp_path, monkeypatch):
    import stat

    ordinary = tmp_path / "store"
    ordinary.mkdir()
    (ordinary / "SKILL.md").write_text("one")
    (tmp_path / "file-alias").symlink_to(ordinary / "SKILL.md")
    (tmp_path / "dir-alias").symlink_to(ordinary, target_is_directory=True)
    (tmp_path / "ignored").write_text("skip")
    (tmp_path / "dangling").symlink_to(tmp_path / "absent")
    os.mkfifo(tmp_path / "pipe")
    real_scandir = worker.os.scandir
    checked, metadata = [], []

    class Entry:
        def __init__(self, entry):
            self.entry, self.name = entry, entry.name

        def is_file(self, *, follow_symlinks):
            assert follow_symlinks is False
            checked.append(self.name)
            return self.entry.is_file(follow_symlinks=False)

        def stat(self, *, follow_symlinks):
            assert follow_symlinks is False
            result = self.entry.stat(follow_symlinks=False)
            metadata.append((self.name, result.st_mode))
            return result

    @contextmanager
    def scan(fd):
        with real_scandir(fd) as entries:
            yield iter(Entry(entry) for entry in entries)

    monkeypatch.setattr(worker.os, "scandir", scan)
    progress = worker.Progress()
    assert worker.count(str(tmp_path), ".", paths=("ignored",),
                        local_roots=(ordinary,), progress=progress) == 3
    assert progress.total == progress.skills_local_total == 3
    assert "ignored" not in checked
    assert {name for name, _ in metadata} == {"store", "file-alias", "dir-alias", "dangling", "pipe"}
    assert sum(stat.S_ISLNK(mode) for _, mode in metadata) == 3
