"""Verify the exact read-only dataset before exposing file or task access."""

import hashlib
import json
import re
from pathlib import Path

from avernet_evolution.core.evolution_strategy.local_v2 import LocalDatasetFiles, _sha256_file


def verify_dataset(root: Path, relative: str, sha: str | None) -> LocalDatasetFiles | None:
    if not relative.startswith("datasets/"):
        return None
    if (
        not sha
        or not re.fullmatch("[a-f0-9]{40}", sha)
        or not re.fullmatch(f"datasets/{sha}/[0-9a-f]{{64}}", relative)
    ):
        raise ValueError("invalid dataset identity")
    index_path = root / "dataset-index.json"
    legacy = not index_path.exists()
    if legacy:
        index_path = root / "tasks-index.json"
    if index_path.is_symlink() or not index_path.is_file():
        raise ValueError("invalid dataset index")
    raw = index_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != relative.rsplit("/", 1)[1]:
        raise ValueError("dataset index changed")
    index = json.loads(raw)
    expected = index.get("file_sha256")
    if index.get("archive_sha") != sha or not isinstance(expected, dict) or not expected:
        raise ValueError("dataset version mismatch")
    if legacy:
        if not index.get("tasks") or index.get("task_count") != len(index["tasks"]):
            raise ValueError("dataset task count mismatch")
    elif index.get("file_count") != len(expected):
        raise ValueError("dataset file count mismatch")
    files = root / ("tasks" if legacy else "files")
    if files.is_symlink() or not files.is_dir():
        raise ValueError("invalid dataset tree")
    seen = set()
    for path in files.rglob("*"):
        if path.is_symlink():
            raise ValueError("unsafe dataset entry")
        if path.is_dir():
            continue
        name = path.relative_to(files).as_posix()
        if not path.is_file() or expected.get(name) != _sha256_file(path):
            raise ValueError("dataset file changed")
        seen.add(name)
    if not seen or seen != set(expected):
        raise ValueError("incomplete dataset")
    return LocalDatasetFiles(files, expected)
