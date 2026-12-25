"""Workspace v1. Ordered ZIP parts use host-derived keys, never plugin-supplied addresses."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

PART_BYTES = 6 * 1024 * 1024
MAX_BYTES = 512 * 1024 * 1024
MAX_ARCHIVES = 32


def _name(name: str) -> bool:
    return isinstance(name, str) and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}\.zip", name))


def _digest(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))


def validate_workspace(items: Any) -> None:
    """Validate before host I/O, even for hand-written sandbox requests."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ARCHIVES:
        raise ValueError("invalid workspace archive count")
    remaining = MAX_BYTES
    names: set[str] = set()
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"name", "size", "sha256", "parts"}:
            raise ValueError("invalid workspace entry")
        name, size, parts = item["name"], item["size"], item["parts"]
        if (
            not _name(name)
            or name.lower() in names
            or type(size) is not int
            or not 0 < size <= remaining
            or not _digest(item["sha256"])
            or not isinstance(parts, list)
            or len(parts) != (size + PART_BYTES - 1) // PART_BYTES
            or not all(_digest(value) for value in parts)
        ):
            raise ValueError("invalid workspace manifest")
        names.add(name.lower())
        remaining -= size


def workspace_usage(archives: dict[str, Path]) -> dict[str, int]:
    """Measure compressed inputs without creating any slot objects or choosing a sampling policy."""
    if not 1 <= len(archives) <= MAX_ARCHIVES:
        raise ValueError("invalid workspace archive count")
    names: set[str] = set()
    total = parts = 0
    for name, path in archives.items():
        if not _name(name) or name.lower() in names or path.is_symlink() or not path.is_file():
            raise ValueError("invalid workspace source")
        names.add(name.lower())
        size = path.stat().st_size
        if not size:
            raise ValueError("empty workspace source")
        total += size
        parts += (size + PART_BYTES - 1) // PART_BYTES
    return {"bytes": total, "parts": parts, "limit_bytes": MAX_BYTES, "remaining_bytes": MAX_BYTES - total}


def stage_workspace(directory: Path, archives: dict[str, Path]) -> list[dict[str, Any]]:
    """Check the whole batch before copying, and enforce the bound again while streaming."""
    usage = workspace_usage(archives)
    if usage["remaining_bytes"] < 0:
        raise ValueError(f"workspace exceeds budget: {usage['bytes']} bytes, limit {MAX_BYTES}")
    items = []
    remaining = MAX_BYTES
    for index, (name, path) in enumerate(archives.items()):
        parts = []
        digest = hashlib.sha256()
        size = 0
        dest = directory / str(index)
        dest.mkdir(parents=True, exist_ok=True)
        with path.open("rb") as source:
            while data := source.read(PART_BYTES):
                if len(data) > remaining:
                    raise ValueError("workspace exceeds budget")
                remaining -= len(data)
                size += len(data)
                digest.update(data)
                (dest / str(len(parts))).write_bytes(data)
                parts.append(hashlib.sha256(data).hexdigest())
        items.append({"name": name, "size": size, "sha256": digest.hexdigest(), "parts": parts})
    validate_workspace(items)
    return items


async def repository_archives(repos, names: list[str], directory: Path) -> dict[str, Path]:
    """Export pinned trees, independently of which target paths may be changed."""
    import asyncio
    import subprocess

    pins = await repos.list_repos()
    if (
        not isinstance(names, list)
        or not names
        or any(not isinstance(name, str) or not _name(name + ".zip") or name not in pins for name in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("unknown or duplicate workspace repository")
    result = {}
    for name in names:
        checkout = await repos.checkout(name, key="prompt")
        sha = pins[name]
        if not re.fullmatch("[0-9a-f]{40}", sha) or checkout.base_sha != sha:
            raise ValueError("workspace repository pin mismatch")
        tree = getattr(checkout, "archive_tree", sha)
        if not re.fullmatch("[0-9a-f]{40}", tree):
            raise ValueError("invalid workspace tree")
        target = directory / (name + ".zip")
        await asyncio.to_thread(
            subprocess.run,
            [
                "git",
                "-C",
                str(checkout.root),
                "archive",
                "--format=zip",
                "-o",
                str(target.resolve()),
                tree,
            ],
            check=True,
        )
        result[target.name] = target
    return result
