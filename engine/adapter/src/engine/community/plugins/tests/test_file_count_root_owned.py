"""Root ownership excludes entries before descent without hiding other failures."""
import json
import logging
import os
import sys

import pytest

from engine.community.kernel.file_count import FileCountPolicy
from engine.community.plugins import file_count as scanner
from engine.community.plugins import file_count_worker as worker


class _Ownership:
    def __init__(self, metadata, uid):
        self._metadata = metadata
        self.st_uid = uid

    def __getattr__(self, name):
        return getattr(self._metadata, name)


def _owners(monkeypatch, root_paths, *, ancestors=()):
    """Vary only ownership; retain real inode, timestamps and I/O."""
    roots = {(p.lstat().st_dev, p.lstat().st_ino) for p in (*root_paths, *ancestors)}
    original_stat, original_metadata = worker.os.stat, worker._read_metadata

    def owned(metadata):
        return _Ownership(metadata, 0 if (metadata.st_dev, metadata.st_ino) in roots else 1001)

    def stat(path, *args, **kwargs):
        return owned(original_stat(path, *args, **kwargs))

    def metadata(entry):
        entry, result = original_metadata(entry)
        return entry, owned(result)

    monkeypatch.setattr(worker.os, "stat", stat)
    monkeypatch.setattr(worker, "_read_metadata", metadata)


@pytest.mark.parametrize("effective", [False, True])
def test_root_entries_pruned_before_open_or_link_expansion(tmp_path, monkeypatch, effective):
    private = tmp_path / "root-private"
    private.mkdir()
    (private / "hidden").write_text("hidden")
    root_file = tmp_path / "root-file"
    root_file.write_text("hidden")
    keep = tmp_path / "keep"
    keep.write_text("one")
    link = tmp_path / "root-link"
    link.symlink_to(keep)
    _owners(monkeypatch, (private, root_file, link))
    real_open, real_readlink = worker._open_directory, worker.os.readlink

    def open_directory(parent, name):
        if name == "root-private":
            raise PermissionError("private directory must not be opened")
        return real_open(parent, name)

    def readlink(path, *args, **kwargs):
        if path == "root-link":
            raise AssertionError("root symlink must not be expanded")
        return real_readlink(path, *args, **kwargs)

    monkeypatch.setattr(worker, "_open_directory", open_directory)
    monkeypatch.setattr(worker.os, "readlink", readlink)
    skipped, progress = {}, worker.Progress()
    assert worker.count(str(tmp_path), ".", skipped, paths=() if effective else None, progress=progress) == 1
    assert progress.total == 1
    assert skipped == {"root_owned": 3}


@pytest.mark.parametrize("path", ["root-private", "root-private/nested"])
def test_requested_root_directory_skipped_before_open(tmp_path, monkeypatch, path):
    private = tmp_path / "root-private"
    private.mkdir()
    (private / "nested").mkdir()
    _owners(monkeypatch, (private,))
    original = worker._open_directory

    def open_directory(parent, name):
        if name == "root-private":
            raise PermissionError("private directory must not be opened")
        return original(parent, name)

    monkeypatch.setattr(worker, "_open_directory", open_directory)
    skipped = {}
    assert worker.count(str(tmp_path), path, skipped) == 0
    assert skipped == {"root_owned": 1}


def test_root_infrastructure_ancestors_do_not_exclude_workspace(tmp_path, monkeypatch):
    (tmp_path / "keep").write_text("one")
    _owners(monkeypatch, (), ancestors=tuple(tmp_path.parents))
    assert worker.count(str(tmp_path), ".") == 1


@pytest.mark.parametrize("directory", [False, True])
def test_nonroot_alias_to_root_target_excluded_before_open(tmp_path, monkeypatch, directory):
    target = tmp_path / "target"
    if directory:
        target.mkdir()
        (target / "file").write_text("hidden")
    else:
        target.write_text("hidden")
    (tmp_path / "alias").symlink_to(target, target_is_directory=directory)
    (tmp_path / "keep").write_text("one")
    _owners(monkeypatch, (target,))
    original = worker._open_directory

    def open_directory(parent, name):
        if name == "target":
            raise PermissionError("root target must not be opened")
        return original(parent, name)

    monkeypatch.setattr(worker, "_open_directory", open_directory)
    skipped = {}
    assert worker.count(str(tmp_path), ".", skipped) == 1
    assert skipped == {"root_owned": 2}


@pytest.mark.parametrize("alias", [False, True])
def test_nonroot_permission_errors_remain_failures(tmp_path, monkeypatch, alias):
    denied = tmp_path / "denied"
    denied.mkdir()
    if alias:
        (tmp_path / "alias").symlink_to(denied, target_is_directory=True)
    _owners(monkeypatch, ())
    original = worker._open_directory

    def open_directory(parent, name):
        if name == "denied":
            raise PermissionError("not root-owned")
        return original(parent, name)

    monkeypatch.setattr(worker, "_open_directory", open_directory)
    with pytest.raises(worker.ScanError, match="^permission_denied$"):
        worker.count(str(tmp_path), "alias" if alias else ".")


def test_root_regular_request_retains_validation(tmp_path, monkeypatch):
    target = tmp_path / "file"
    target.write_text("one")
    _owners(monkeypatch, (target,))
    with pytest.raises(worker.ScanError, match="^not_directory$"):
        worker.count(str(tmp_path), "file")
    with pytest.raises(worker.ScanError, match="^path_forbidden$"):
        worker.count(str(tmp_path), "../file")


def test_root_local_content_not_in_total_or_local_counts(tmp_path, monkeypatch):
    local = tmp_path / "workspace/skills/skills-local"
    local.mkdir(parents=True)
    excluded = local / "root-file"
    excluded.write_text("hidden")
    (local / "keep").write_text("one")
    (tmp_path / "workspace/ordinary").write_text("one")
    (tmp_path / "workspace/ignored").mkdir()
    (tmp_path / "workspace/ignored/file").write_text("hidden")
    _owners(monkeypatch, (excluded,))
    progress, skipped = worker.Progress(), {}
    assert worker.count(str(tmp_path), "workspace", skipped, paths=("workspace/ignored",),
                        local_roots=(local,), progress=progress) == 2
    assert (progress.total, progress.skills_local_total) == (2, 1)
    assert skipped == {"root_owned": 1}


def test_nonroot_unreadable_file_contents_still_counted(tmp_path, monkeypatch):
    target = tmp_path / "file"
    target.write_text("one")
    target.chmod(0)
    _owners(monkeypatch, ())
    try:
        assert worker.count(str(tmp_path), ".") == 1
    finally:
        target.chmod(0o600)


def test_worker_ipc_separates_root_exclusions_from_links(tmp_path, monkeypatch, capsys):
    target = tmp_path / "root-file"
    target.write_text("hidden")
    (tmp_path / "dangling").symlink_to(tmp_path / "missing")
    _owners(monkeypatch, (target,))
    monkeypatch.setattr(sys, "argv", [worker.__file__, str(tmp_path), "."])
    worker.main()
    assert json.loads(capsys.readouterr().out) == {
        "file_count": 0, "skills_local_file_count": 0, "skipped_root_owned": 1, "skipped_links": {"dangling": 1},
    }


@pytest.mark.asyncio
async def test_completion_logs_root_exclusions_without_public_response_change(tmp_path, monkeypatch, caplog):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "keep").write_text("one")
    (root / "root-file").write_text("hidden")
    (root / "root-private").mkdir()
    script = tmp_path / "worker.py"
    script.write_text(f"""import runpy
state = runpy.run_path({worker.__file__!r})
globals_ = state['main'].__globals__
original = globals_['_read_metadata']
class Ownership:
    def __init__(self, metadata, uid):
        self.metadata, self.st_uid = metadata, uid
    def __getattr__(self, name):
        return getattr(self.metadata, name)
def metadata(entry):
    entry, result = original(entry)
    return entry, Ownership(result, 0 if entry.name.startswith('root-') else 1001)
globals_['_read_metadata'] = metadata
state['main']()
""")
    monkeypatch.setattr(scanner, "_WORKER", str(script))
    with caplog.at_level(logging.INFO, logger="engine.file_count"):
        result = await scanner.count_files(root, ".", policy=FileCountPolicy((), 0))
    event = next(record for record in caplog.records if record.msg == "engine.file_count.scan_completed")
    assert result["file_count"] == 1
    assert result["complete"] is True
    assert result["timed_out"] is False
    assert "skipped_root_owned" not in result
    assert event.skipped_root_owned == 2
    assert event.skipped_links == {}


def test_requested_root_symlink_is_not_expanded(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    (target / "file").write_text("hidden")
    link = tmp_path / "alias"
    link.symlink_to(target, target_is_directory=True)
    _owners(monkeypatch, (link,))
    original = worker.os.readlink

    def readlink(path, *args, **kwargs):
        if path == "alias":
            raise AssertionError("root symlink must not be expanded")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(worker.os, "readlink", readlink)
    skipped = {}
    assert worker.count(str(tmp_path), "alias", skipped) == 0
    assert skipped == {"root_owned": 1}


def test_root_special_file_request_retains_not_directory(tmp_path, monkeypatch):
    target = tmp_path / "pipe"
    os.mkfifo(target)
    _owners(monkeypatch, (target,))
    with pytest.raises(worker.ScanError, match="^not_directory$"):
        worker.count(str(tmp_path), "pipe")
