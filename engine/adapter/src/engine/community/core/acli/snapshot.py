"""Publish a Bootloader-compatible market CLI snapshot on the bot-data mount."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import logging
import os
import posixpath
import re
import stat
import tarfile
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import BinaryIO

log = logging.getLogger("engine.acli")
MAX_BUNDLE_BYTES = 500 * 1024 * 1024
_ARCHIVE_WRITE_BUFFER_BYTES = 4 * 1024 * 1024
_ARCHIVE_GZIP_COMPRESSLEVEL = 1
_EXCLUDED_ARCHIVE_PATHS = frozenset({
    PurePosixPath("acli-home/.npm"),
    PurePosixPath("acli-home/.cache"),
})
_ARCHIVE_NAME = re.compile(r"cli-bundle\.[0-9a-f]{64}\.tar\.gz")


def has_committed_snapshot(directory: Path) -> bool:
    """An empty snapshot also ends the one-time import from the legacy NAS."""
    pointer = directory / "cli-bundle.json"
    try:
        mode = pointer.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError("invalid market CLI snapshot pointer")
    data = json.loads(pointer.read_bytes())
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("unsupported market CLI bundle schema")
    archive, digest, size, codes, updated_at = (
        data[key] for key in ("archive", "sha256", "size_bytes", "cli_codes", "updated_at")
    )
    if (
        type(size) is not int or not 0 <= size <= MAX_BUNDLE_BYTES
        or not isinstance(codes, list) or any(not isinstance(code, str) or not code for code in codes)
        or not isinstance(updated_at, str) or not updated_at.strip()
    ):
        raise ValueError("invalid market CLI snapshot metadata")
    if archive is None:
        if digest is not None or size or codes:
            raise ValueError("invalid empty market CLI snapshot")
    elif (
        not isinstance(archive, str) or _ARCHIVE_NAME.fullmatch(archive) is None
        or not isinstance(digest, str) or archive != f"cli-bundle.{digest}.tar.gz"
        or not size or not codes
    ):
        raise ValueError("invalid market CLI archive metadata")
    return True


class _BundleWriter:
    """Hash and bound compressed bytes before writing them to the mount."""

    def __init__(self, output: BinaryIO) -> None:
        self.output = output
        self.digest = hashlib.sha256()
        self.size = 0

    def write(self, data: bytes) -> int:
        size = self.size + len(data)
        if size > MAX_BUNDLE_BYTES:
            raise ValueError("market CLI bundle exceeds the 500 MiB limit")
        written = self.output.write(data)
        if written != len(data):
            raise OSError("incomplete market CLI bundle write")
        self.digest.update(data)
        self.size = size
        return written


def _checked_member(root: Path, member: tarfile.TarInfo) -> tarfile.TarInfo:
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts or "\0" in member.name:
        raise ValueError("invalid market CLI archive path")
    if member.issym():
        target = PurePosixPath(member.linkname)
        normalized = PurePosixPath(posixpath.normpath(str(path.parent / target)))
        if target.is_absolute() or not member.linkname or ".." in normalized.parts:
            raise ValueError("market CLI archive symlink points outside the install root")
        resolved = root / path.parent
        for part in target.parts:
            resolved = (resolved / part).resolve()
            if not resolved.is_relative_to(root):
                raise ValueError("market CLI archive symlink points outside the install root")
    elif not (member.isdir() or member.isfile() or member.islnk()):
        raise ValueError("unsupported market CLI archive member")
    return member


def _archive_paths(path: Path, *, root: Path | None = None) -> Iterator[Path]:
    archive_root = path if root is None else root
    rel = PurePosixPath(path.relative_to(archive_root).as_posix())
    if rel in _EXCLUDED_ARCHIVE_PATHS:
        return
    mode = path.lstat().st_mode
    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
        raise ValueError("unsupported market CLI archive member")
    yield path
    if stat.S_ISDIR(mode):
        for child in sorted(path.iterdir()):
            yield from _archive_paths(child, root=archive_root)


def _write_archive(root: Path, directory: Path) -> tuple[str, str, int]:
    if not root.is_dir() or root.is_symlink():
        raise ValueError("invalid market CLI install root")
    root = root.resolve()
    with tempfile.NamedTemporaryFile(
        dir=directory, prefix=".cli-bundle-", buffering=0, delete=False,
    ) as tmp:
        temp_path = Path(tmp.name)
        try:
            with io.BufferedWriter(tmp.file, buffer_size=_ARCHIVE_WRITE_BUFFER_BYTES) as buffered:
                writer = _BundleWriter(buffered)
                with gzip.GzipFile(
                    filename="",
                    fileobj=writer,
                    mode="wb",
                    compresslevel=_ARCHIVE_GZIP_COMPRESSLEVEL,
                    mtime=0,
                ) as stream:
                    with tarfile.open(fileobj=stream, mode="w|") as archive:
                        for path in _archive_paths(root, root=root):
                            archive.add(
                                path, arcname=path.relative_to(root).as_posix(), recursive=False,
                                filter=lambda member: _checked_member(root, member),
                            )
            digest = writer.digest.hexdigest()
            name = f"cli-bundle.{digest}.tar.gz"
            target = directory / name
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise ValueError("invalid market CLI archive destination")
            if target.exists():
                with target.open("rb") as existing:
                    if (
                        target.stat().st_size != writer.size
                        or hashlib.file_digest(existing, "sha256").hexdigest() != digest
                    ):
                        raise ValueError("existing market CLI archive does not match its content address")
            else:
                temp_path.replace(target)
            return name, digest, writer.size
        finally:
            temp_path.unlink(missing_ok=True)


def publish_snapshot(root: Path, directory: Path, cli_codes: list[str]) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    archive, digest, size = _write_archive(root, directory) if cli_codes else (None, None, 0)
    pointer = {
        "schema_version": 1,
        "archive": archive,
        "sha256": digest,
        "size_bytes": size,
        "cli_codes": sorted(set(cli_codes)),
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    }
    payload = json.dumps(pointer) + "\n"
    with tempfile.NamedTemporaryFile(
        dir=directory, mode="w", encoding="utf-8", prefix=".cli-pointer-", delete=False,
    ) as tmp:
        temp_path = Path(tmp.name)
        try:
            tmp.write(payload)
            tmp.close()
            os.replace(temp_path, directory / "cli-bundle.json")
        finally:
            temp_path.unlink(missing_ok=True)
    try:
        for path in directory.iterdir():
            if path.name != archive and _ARCHIVE_NAME.fullmatch(path.name):
                path.unlink()
    except OSError as error:
        log.warning("market_cli_old_archive_cleanup_failed reason=%s", type(error).__name__)
    return payload
