"""Fixed isolated worker: count entries with confined symlink traversal.

This module is also directly executable; only stdlib imports are needed.
"""
from __future__ import annotations

import errno
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from contextlib import contextmanager, nullcontext
from itertools import islice
import json
import mmap
import os
from pathlib import Path
import stat
import struct
import sys


EFFECTIVE_SCAN_WORKERS = 4
PROGRESS_SIZE = 49
START_SCAN = b"\x01"
PROGRESS_ERRORS = (
    "invalid_path", "path_forbidden", "not_directory", "path_not_found", "directory_changed",
    "permission_denied", "scan_failed", "unsupported",
)
_PROGRESS_RECORD = struct.Struct("=QQQ")


def read_progress(buffer) -> tuple[int, int, int]:
    """Read only the committed slot, after the worker has been reaped."""
    return _PROGRESS_RECORD.unpack_from(buffer, buffer[48] * 24)


class Progress:
    """Fixed two-slot checkpoint, no locks or per-file IPC/log output."""

    def __init__(self, buffer=None):
        self.buffer = buffer
        self.total = 0
        self.skills_local_total = 0

    def publish(self, state: int = 0) -> None:
        # COSEC: commit a complete inactive slot with one byte; kill cannot expose a torn count.
        if self.buffer is None:
            return
        slot = 1 - self.buffer[48]
        _PROGRESS_RECORD.pack_into(self.buffer, slot * 24, self.total, self.skills_local_total, state)
        self.buffer[48] = slot

    def advance(self, is_local: bool = False) -> None:
        self.total += 1
        self.skills_local_total += int(is_local)
        self.publish()


class ScanError(Exception):
    """Safe worker error identifier."""


class SkipLink(Exception):
    """An abnormal link contributes zero, without hiding ordinary scan errors."""


def _identity(metadata):
    return metadata.st_dev, metadata.st_ino


@contextmanager
def _resolve(path: Path, roots: tuple[Path, ...], hops=0, terminal_stat_only=False, directory_request=False):
    """Retain and verify all opened ancestors, including across link expansion."""
    descriptors = [os.open("/", os.O_RDONLY | os.O_DIRECTORY)]
    ancestors = []
    current = Path("/")
    try:
        for index, component in enumerate(path.parts[1:]):
            parent = descriptors[-1]
            next_path = current.parent if component == ".." else current / component
            # COSEC: resolve links before '..'; never inspect an unrelated subtree.
            if not any(next_path.is_relative_to(root) or root.is_relative_to(next_path) for root in roots):
                raise SkipLink("outside")
            metadata = os.stat(component, dir_fd=parent, follow_symlinks=False)
            # Root-owned scan entries are excluded before opening; infrastructure ancestors remain traversable.
            if (metadata.st_uid == 0 and any(next_path.is_relative_to(root) for root in roots)
                    and not (directory_request and index == len(path.parts) - 2
                             and not stat.S_ISDIR(metadata.st_mode) and not stat.S_ISLNK(metadata.st_mode))):
                raise SkipLink("root_owned")
            if stat.S_ISLNK(metadata.st_mode):
                if hops >= 40:
                    raise SkipLink("cycle")
                target = os.readlink(component, dir_fd=parent)
                # COSEC: trust configured root chains; keep the requested suffix unresolved.
                if any(root.is_relative_to(current / component) for root in roots):
                    target = os.path.realpath(current / target)
                _same_entry(parent, component, metadata)
                destination = current / target
                destination = destination.joinpath(*path.parts[index + 2:])
                resolved_target = False
                try:
                    with _resolve(destination, roots, hops + 1, terminal_stat_only, directory_request) as resolved:
                        resolved_target = True
                        yield resolved
                except (FileNotFoundError, NotADirectoryError):
                    if resolved_target:
                        raise
                    raise SkipLink("dangling") from None
                _same_entry(parent, component, metadata)
                break
            current = next_path
            if stat.S_ISDIR(metadata.st_mode) and not (terminal_stat_only and index == len(path.parts) - 2):
                child = _open_directory(parent, component)
                descriptors.append(child)
                if _identity(os.fstat(child)) != _identity(metadata):
                    raise ScanError("directory_changed")
                ancestors.append((parent, component, metadata))
            elif index != len(path.parts) - 2:
                raise NotADirectoryError
            else:
                yield None, metadata, current
                _same_entry(parent, component, metadata)
                break
        else:
            if not any(current.is_relative_to(root) for root in roots):
                raise SkipLink("outside")
            yield descriptors[-1], os.fstat(descriptors[-1]), current
        for parent, component, metadata in ancestors:
            _same_entry(parent, component, metadata)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _open_directory(parent: int, name: str) -> int:
    # 以下为安全注释COSEC：每段路径都相对可信 fd 打开并拒绝链接，防止校验后替换逃逸。
    try:
        return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as error:
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            if stat.S_ISLNK(os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode):
                raise ScanError("path_forbidden") from None
        raise


def _same_entry(parent: int, name: str, original: os.stat_result) -> None:
    current = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if (current.st_dev, current.st_ino) != (original.st_dev, original.st_ino):
        raise ScanError("directory_changed")


def _read_metadata(entry):
    return entry, entry.stat(follow_symlinks=False)


def _entries_with_metadata(entries, logical, ignored, pool, progress):
    eligible = (entry for entry in entries if logical / entry.name not in ignored)
    if pool is None:
        for entry in eligible:
            yield _read_metadata(entry)
        return
    while batch := tuple(islice(eligible, EFFECTIVE_SCAN_WORKERS)):
        futures = [pool.submit(_read_metadata, entry) for entry in batch]
        rows = {}
        try:
            for future in as_completed(futures):
                rows[future] = future.result()
        except Exception as error:
            code = ("permission_denied" if isinstance(error, PermissionError) else
                    "directory_changed" if isinstance(error, (FileNotFoundError, NotADirectoryError)) else
                    "scan_failed")
            # COSEC: preserve observed failure even if another stat blocks until the hard deadline.
            if progress is not None:
                progress.publish(2 + PROGRESS_ERRORS.index(code))
            raise
        finally:
            # COSEC: retain directory fds until all readers finish, including on error.
            wait(futures)
        for future in futures:
            yield rows[future]


def _keep_skill_content(logical, physical, skill_roots, local_roots):
    """Retain skill containers, local stores and their aliases, never store neighbours."""
    if not any(path.is_relative_to(root) for path in (logical, physical) for root in skill_roots):
        return True
    return any(path.is_relative_to(local) or local.is_relative_to(path)
               for path in (logical, physical) for local in local_roots)


def _scan(
    directory: int, physical: Path, roots: tuple[Path, ...], active: set, skipped: dict,
    *, logical: Path | None = None, ignored: frozenset[Path] = frozenset(), local_roots: tuple[Path, ...] = (),
    progress: Progress | None = None, is_local: bool = False, pool=None, skill_roots: tuple[Path, ...] = (),
) -> int:
    logical = physical if logical is None else logical
    is_local = is_local or any(physical.is_relative_to(root) or logical.is_relative_to(root) for root in local_roots)
    if not is_local and not _keep_skill_content(logical, physical, skill_roots, local_roots):
        skipped["non_local_skills"] = skipped.get("non_local_skills", 0) + 1
        return 0
    before = os.fstat(directory)
    active = active | {_identity(before)}
    total = 0
    with os.scandir(directory) as entries:
        for entry, metadata in _entries_with_metadata(entries, logical, ignored, pool, progress):
            logical_child = logical / entry.name
            physical_child = physical / entry.name
            if (not is_local and not stat.S_ISLNK(metadata.st_mode)
                    and not _keep_skill_content(logical_child, physical_child, skill_roots, local_roots)):
                skipped["non_local_skills"] = skipped.get("non_local_skills", 0) + 1
                continue
            if metadata.st_uid == 0:
                skipped["root_owned"] = skipped.get("root_owned", 0) + 1
                continue
            if stat.S_ISREG(metadata.st_mode):
                total += 1
                if progress is not None:
                    progress.advance(is_local or any(physical_child.is_relative_to(root) for root in local_roots))
            elif stat.S_ISDIR(metadata.st_mode):
                child = _open_directory(directory, entry.name)
                try:
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                        raise ScanError("directory_changed")
                    if _identity(opened) in active:
                        skipped["cycle"] = skipped.get("cycle", 0) + 1
                    else:
                        total += _scan(child, physical_child, roots, active, skipped,
                                       logical=logical_child, ignored=ignored, local_roots=local_roots, progress=progress, is_local=is_local, pool=pool,
                                       skill_roots=skill_roots)
                    _same_entry(directory, entry.name, opened)
                finally:
                    os.close(child)
            elif stat.S_ISLNK(metadata.st_mode):
                target_regular = False
                try:
                    with _resolve(physical_child, roots) as (child, target, resolved):
                        if not is_local and not _keep_skill_content(logical_child, resolved, skill_roots, local_roots):
                            _same_entry(directory, entry.name, metadata)
                            raise SkipLink("non_local_skills")
                        if stat.S_ISREG(target.st_mode):
                            total += 1
                            target_regular = True
                        elif child is not None:
                            if _identity(target) in active:
                                raise SkipLink("cycle")
                            total += _scan(child, resolved, roots, active, skipped,
                                           logical=logical_child, ignored=ignored, local_roots=local_roots, progress=progress, is_local=is_local, pool=pool,
                                           skill_roots=skill_roots)
                    _same_entry(directory, entry.name, metadata)
                    if target_regular and progress is not None:
                        progress.advance(is_local or any(physical_child.is_relative_to(root) or resolved.is_relative_to(root)
                                                        for root in local_roots))
                except SkipLink as error:
                    reason = str(error)
                    skipped[reason] = skipped.get(reason, 0) + 1
    after = os.fstat(directory)
    if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
        raise ScanError("directory_changed")
    return total


def _local_targets(local_roots: tuple[Path, ...], roots: tuple[Path, ...]) -> tuple[Path, ...]:
    """Identify local store aliases without opening or enumerating their contents."""
    targets = set(local_roots)
    for local in local_roots:
        try:
            with _resolve(local, roots, terminal_stat_only=True) as (_, _, physical):
                targets.add(physical)
        except (FileNotFoundError, NotADirectoryError, PermissionError, SkipLink):
            # Missing/abnormal stores retain their layout identity without widening roots.
            continue
    return tuple(targets)


def count(
    root: str, path: str, skipped: dict | None = None, *,
    allowed_roots: tuple[Path, ...] | None = None,
    paths: tuple[str, ...] | None = None, local_roots: tuple[Path, ...] = (),
    progress: Progress | None = None,
) -> int:
    """Count logical entries; skip abnormal links inside the allowed roots."""
    if not path.strip() or "\x00" in path or len(path) > 4096:
        raise ScanError("invalid_path")
    trusted = Path(root)
    requested = Path(path)
    # 以下为安全注释COSEC：只接受引擎根内路径，禁止父级引用；不使用 resolve 后绝对重开。
    if not trusted.is_absolute() or ".." in trusted.parts:
        raise ScanError("path_forbidden")
    if ".." in requested.parts:
        raise ScanError("path_forbidden")
    roots = (trusted, trusted.parent / "openclawExt") if allowed_roots is None else allowed_roots
    # COSEC: only the composition root grants the configured scan boundaries.
    if not roots or any(not item.is_absolute() or item == Path("/") or ".." in item.parts for item in roots):
        raise ScanError("path_forbidden")
    # COSEC: deployment-configured aliases authorize their physical targets, not their parents.
    physical_roots = tuple(Path(os.path.realpath(item)) for item in roots)
    if any(item == Path("/") for item in physical_roots):
        raise ScanError("path_forbidden")
    roots = tuple(dict.fromkeys((*roots, *physical_roots)))
    requested = requested if requested.is_absolute() else trusted / requested
    if not any(requested.is_relative_to(allowed) for allowed in roots):
        raise ScanError("path_forbidden")
    ignored = frozenset()
    if paths is not None:
        if not requested.is_relative_to(trusted):
            raise ScanError("unsupported")
        ignored = frozenset(trusted / item for item in paths)
        if any(part in ignored for part in (requested, *requested.parents)):
            return 0
    # COSEC: only layout-owned local roots identify skill containers; physical stores never grant their parent.
    skill_roots = _local_targets(tuple(local.parent for local in local_roots if local.name == "skills-local"), roots) if paths is not None else ()
    local_roots = _local_targets(local_roots, roots)
    if skipped is None:
        skipped = {}
    scanning = False
    try:
        with _resolve(requested, roots, directory_request=True) as (directory, metadata, physical):
            if directory is None:
                raise ScanError("not_directory")
            scanning = True
            executor = ThreadPoolExecutor(max_workers=EFFECTIVE_SCAN_WORKERS) if paths is not None else nullcontext(None)
            with executor as pool:
                return _scan(directory, physical, roots, set(), skipped,
                             logical=requested, ignored=ignored, local_roots=local_roots, progress=progress, pool=pool,
                             skill_roots=skill_roots)
    except SkipLink as error:
        reason = str(error)
        skipped[reason] = skipped.get(reason, 0) + 1
        return 0
    except FileNotFoundError:
        raise ScanError("directory_changed" if scanning else "path_not_found") from None
    except NotADirectoryError:
        raise ScanError("directory_changed" if scanning else "not_directory") from None
    except PermissionError:
        raise ScanError("permission_denied") from None
    except OSError:
        raise ScanError("scan_failed") from None


def main() -> None:
    buffer = None
    progress = Progress()
    try:
        if "--progress-fd" in sys.argv[4:]:
            index = sys.argv.index("--progress-fd", 4)
            buffer = mmap.mmap(int(sys.argv[index + 1]), PROGRESS_SIZE)
            progress = Progress(buffer)
            # COSEC: never scan before the parent owns the Process and explicitly releases it.
            if sys.stdin.buffer.read(1) != START_SCAN:
                raise ScanError("scan_failed")
        skipped = {}
        roots = tuple(Path(item) for item in json.loads(sys.argv[3])) if len(sys.argv) > 3 else None
        options = {}
        if buffer is not None or (len(sys.argv) > 4 and sys.argv[4] == "effective"):
            # COSEC: parent-validated policy arrives over bounded stdin, never shell or argv.
            payload = sys.stdin.buffer.read(6 * 1024 * 1024 + 65537)
            if len(payload) > 6 * 1024 * 1024 + 65536:
                raise ScanError("invalid_path")
            policy = json.loads(payload)
            options = {"paths": None if policy["paths"] is None else tuple(policy["paths"]),
                       "local_roots": tuple(Path(item) for item in policy["local_roots"])}
        result = {"file_count": count(sys.argv[1], sys.argv[2], skipped, allowed_roots=roots,
                                      progress=progress, **options),
                  "skills_local_file_count": progress.skills_local_total}
        if non_local_skills := skipped.pop("non_local_skills", 0):
            result["skipped_non_local_skills"] = non_local_skills
        if root_owned := skipped.pop("root_owned", 0):
            result["skipped_root_owned"] = root_owned
        if skipped:
            result["skipped_links"] = skipped
    except ScanError as error:
        result = {"error": str(error)}
    except Exception:
        # 以下为安全注释COSEC：IPC 和日志都不输出原始异常或文件系统内部路径。
        result = {"error": "scan_failed"}
    if "error" in result:
        code = result["error"] if result["error"] in PROGRESS_ERRORS else "scan_failed"
        progress.publish(2 + PROGRESS_ERRORS.index(code))
    else:
        progress.publish(1)
    if buffer is not None:
        buffer.close()
    print(json.dumps(result))


if __name__ == "__main__":
    main()
