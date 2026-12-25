"""Mounted snapshots cannot fall back to scanning a mutable directory."""

import asyncio
import hashlib
import json

import pytest

from avernet_evolution.core.evolution_strategy import (
    CapabilityNotGranted,
    LocalTaskArchive,
    StaticRevision,
    build_context,
)
from avernet_evolution.plugins.dataset import verify_dataset


@pytest.mark.parametrize("generic", [False, True])
@pytest.mark.parametrize("fault", ["index", "sha", "missing", "extra", "link", "file"])
def test_dataset_integrity(tmp_path, fault, generic):
    sha = "1" * 40
    root = tmp_path / ("files" if generic else "tasks")
    root.mkdir()
    fp = root / "data"
    fp.write_bytes(b"ok")
    index = tmp_path / ("dataset-index.json" if generic else "tasks-index.json")
    index.write_text(
        json.dumps(
            dict(
                archive_sha=sha,
                **({"file_count": 1} if generic else {"task_count": 1, "tasks": [{}]}),
                file_sha256={"data": hashlib.sha256(b"ok").hexdigest()},
            )
        )
    )
    rel = f"datasets/{sha}/" + hashlib.sha256(index.read_bytes()).hexdigest()
    files = verify_dataset(tmp_path, rel, sha)
    assert asyncio.run(files.list_files()) == ["data"]
    assert asyncio.run(files.read_file("data")) == b"ok"
    verify_dataset(tmp_path, "aicoding", None)
    if fault == "index":
        index.write_bytes(b"{}")
    if fault == "sha":
        sha = "2" * 40
    if fault == "missing":
        fp.unlink()
    if fault == "extra":
        (root / "other").touch()
    if fault == "link":
        (root / "alias").symlink_to("data")
    if fault == "file":
        fp.write_bytes(b"new")
    with pytest.raises(ValueError):
        verify_dataset(tmp_path, rel, sha)


def test_files_are_gated_and_only_indexed_paths_can_be_read(tmp_path):
    from avernet_evolution.core.evolution_strategy.local_v2 import LocalDatasetFiles

    root = tmp_path / "files"
    root.mkdir()
    fp = root / "report.md"
    fp.write_bytes(b"demo")
    (root / "unindexed").touch()
    provider = LocalDatasetFiles(root, {"report.md": hashlib.sha256(b"demo").hexdigest()})
    parent = StaticRevision(id="sha256:" + "a" * 64, seq="r1", files={})
    ctx = build_context(parent=parent, dataset=provider)
    with pytest.raises(CapabilityNotGranted):
        asyncio.run(ctx.dataset.list_files())
    ctx = build_context(parent=parent, dataset=provider, granted=["dataset.files@1"])
    assert asyncio.run(ctx.dataset.list_files()) == ["report.md"]
    for bad in ("unindexed", "../report.md", "/report.md", "./report.md"):
        with pytest.raises(ValueError):
            asyncio.run(ctx.dataset.read_file(bad))
    fp.write_bytes(b"changed")
    with pytest.raises(ValueError):
        asyncio.run(ctx.dataset.read_file("report.md"))


@pytest.mark.parametrize("fault", ["empty", "identity", "missing", "escape", "session", "invalid", None])
def test_task_adapter_checks_its_own_format(tmp_path, fault):
    files = tmp_path / "files"
    task = files / "app/space/one"
    task.mkdir(parents=True)
    doc = {"app": "app", "space_id": "space", "dima_id": "one"}
    if fault == "identity":
        doc["app"] = "other"
    if fault == "escape":
        doc["prs"] = [{"snapshot": "../../other"}]
    if fault == "session":
        doc["sessions"] = [".."]
    if fault != "empty":
        (task / "task.json").write_text(json.dumps(doc))
    if fault != "missing":
        (task / "dima.json").write_text("[]" if fault == "invalid" else "{}")
    (files / "tasks-index.json").write_text("untrusted")
    archive = LocalTaskArchive(tmp_path, dataset_files=files)
    if fault:
        with pytest.raises(ValueError):
            asyncio.run(archive.list_tasks())
    else:
        assert archive.task_tree() == files
        assert asyncio.run(archive.list_tasks())[0].task_key == "app/space/one"
