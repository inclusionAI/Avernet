"""Fixed isolated worker: count entries with confined symlink traversal.

This module is also directly executable; only stdlib imports are needed.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import stat
import sys

MAX_IGNORE_RULE_BYTES = 1024 * 1024
MAX_CONFIG_STDIN_BYTES = 2 * 1024 * 1024
SKILLS_LOCAL_SEGMENT = "skills-local"


class ScanError(Exception):
    """Safe worker error identifier."""


class SkipLink(Exception):
    """An abnormal link contributes zero, without hiding ordinary scan errors."""


@dataclass(frozen=True)
class _FilterConfig:
    rule_set: frozenset[tuple[str, ...]]
    rule_roots: tuple[tuple[Path, tuple[str, ...]], ...]
    allowed_roots: tuple[Path, ...]
    exclude_skills_local: bool

    @property
    def enabled(self) -> bool:
        return bool(self.rule_set) or self.exclude_skills_local


def _identity(metadata):
    return metadata.st_dev, metadata.st_ino


def _normalize_ignore_path(path: str) -> str:
    # COSEC: literal relative paths only; never interpret glob or rsync filter syntax.
    if not isinstance(path, str) or len(path) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in path):
        raise ScanError("invalid_ignore_path")
    while path.startswith("./"):
        path = path[2:]
    path = path.rstrip("/")
    if (
        not path
        or path.startswith(("/", "#", "!"))
        or any(c in path for c in "*?[]\\")
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise ScanError("invalid_ignore_path")
    return path


def _compile_ignore_rules(ignore_paths) -> frozenset[tuple[str, ...]]:
    if not isinstance(ignore_paths, (list, tuple)):
        raise ScanError("invalid_ignore_path")
    normalized = tuple(dict.fromkeys(_normalize_ignore_path(item) for item in ignore_paths))
    if sum(len(item.encode("utf-8")) + 1 for item in normalized) > MAX_IGNORE_RULE_BYTES:
        raise ScanError("invalid_ignore_path")
    return frozenset(tuple(item.split("/")) for item in normalized)


def _compile_rule_roots(
    rule_roots: tuple[tuple[Path, str], ...] | None,
    trusted: Path,
) -> tuple[tuple[Path, tuple[str, ...]], ...]:
    raw_roots = ((trusted, ""),) if rule_roots is None else rule_roots
    compiled: list[tuple[Path, tuple[str, ...]]] = []
    for base, prefix in raw_roots:
        if not isinstance(base, Path) or not base.is_absolute() or base == Path("/") or ".." in base.parts:
            raise ScanError("path_forbidden")
        if not isinstance(prefix, str):
            raise ScanError("invalid_ignore_path")
        prefix_parts = tuple(_normalize_ignore_path(prefix).split("/")) if prefix else ()
        compiled.append((base, prefix_parts))
    return tuple(compiled)


def _matches_ignore_rule(
    candidate: Path,
    rule_roots: tuple[tuple[Path, tuple[str, ...]], ...],
    rule_set: frozenset[tuple[str, ...]],
) -> bool:
    for base, prefix_parts in rule_roots:
        if candidate.is_relative_to(base):
            parts = prefix_parts + candidate.relative_to(base).parts
            for depth in range(1, len(parts) + 1):
                if parts[:depth] in rule_set:
                    return True
    return False


def _is_skills_local_path(
    candidate: Path,
    allowed_roots: tuple[Path, ...],
    *,
    is_file: bool,
) -> bool:
    for allowed in allowed_roots:
        if candidate.is_relative_to(allowed):
            rel_parts = candidate.relative_to(allowed).parts
            segments = rel_parts[:-1] if is_file else rel_parts
            if SKILLS_LOCAL_SEGMENT in segments:
                return True
    return False


def _match_reason(candidate: Path, *, is_file: bool, config: _FilterConfig) -> str | None:
    if config.rule_set and _matches_ignore_rule(candidate, config.rule_roots, config.rule_set):
        return "build_ignore"
    if config.exclude_skills_local and _is_skills_local_path(candidate, config.allowed_roots, is_file=is_file):
        return "skills_local"
    return None


def _exclusion_reason(
    logical: Path,
    physical: Path | None,
    *,
    is_file: bool,
    config: _FilterConfig,
) -> str | None:
    reason = _match_reason(logical, is_file=is_file, config=config)
    if reason is not None:
        return reason
    if physical is not None and physical != logical:
        return _match_reason(physical, is_file=is_file, config=config)
    return None


def _record_excluded(excluded: dict, reason: str) -> None:
    excluded[reason] = excluded.get(reason, 0) + 1


@contextmanager
def _resolve(path: Path, roots: tuple[Path, ...], hops=0):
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
            if stat.S_ISLNK(metadata.st_mode):
                # COSEC: trusted root ancestry itself must never be redirected.
                if not any((current / component).is_relative_to(root) and current / component != root for root in roots):
                    raise ScanError("path_forbidden")
                if hops >= 40:
                    raise SkipLink("cycle")
                target = os.readlink(component, dir_fd=parent)
                _same_entry(parent, component, metadata)
                destination = current / target
                destination = destination.joinpath(*path.parts[index + 2:])
                resolved_target = False
                try:
                    with _resolve(destination, roots, hops + 1) as resolved:
                        resolved_target = True
                        yield resolved
                except (FileNotFoundError, NotADirectoryError):
                    if resolved_target:
                        raise
                    raise SkipLink("dangling") from None
                _same_entry(parent, component, metadata)
                break
            current = next_path
            if stat.S_ISDIR(metadata.st_mode):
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


def _scan(
    directory: int,
    physical: Path,
    logical: Path,
    roots: tuple[Path, ...],
    active: set,
    skipped: dict,
    filter_config: _FilterConfig,
    excluded: dict,
) -> int:
    before = os.fstat(directory)
    active = active | {_identity(before)}
    total = 0
    filtering = filter_config.enabled
    with os.scandir(directory) as entries:
        for entry in entries:
            metadata = entry.stat(follow_symlinks=False)
            child_logical = logical / entry.name
            child_physical = physical / entry.name
            if stat.S_ISREG(metadata.st_mode):
                if filtering:
                    reason = _exclusion_reason(child_logical, child_physical, is_file=True, config=filter_config)
                    if reason is not None:
                        _record_excluded(excluded, reason)
                        continue
                total += 1
            elif stat.S_ISDIR(metadata.st_mode):
                # Prune excluded directories before opening their file descriptors.
                if filtering:
                    reason = _exclusion_reason(child_logical, child_physical, is_file=False, config=filter_config)
                    if reason is not None:
                        _record_excluded(excluded, reason)
                        continue
                child = _open_directory(directory, entry.name)
                try:
                    opened = os.fstat(child)
                    if (opened.st_dev, opened.st_ino) != (metadata.st_dev, metadata.st_ino):
                        raise ScanError("directory_changed")
                    if _identity(opened) in active:
                        skipped["cycle"] = skipped.get("cycle", 0) + 1
                    else:
                        total += _scan(
                            child, child_physical, child_logical, roots, active, skipped, filter_config, excluded,
                        )
                    _same_entry(directory, entry.name, opened)
                finally:
                    os.close(child)
            elif stat.S_ISLNK(metadata.st_mode):
                if filtering:
                    reason = _exclusion_reason(child_logical, child_physical, is_file=False, config=filter_config)
                    if reason is not None:
                        _record_excluded(excluded, reason)
                        continue
                try:
                    # COSEC: resolve relative link targets against physical parent, not lexical parent.
                    with _resolve(child_physical, roots) as (child, target, resolved):
                        if stat.S_ISREG(target.st_mode):
                            if filtering:
                                reason = _exclusion_reason(resolved, None, is_file=True, config=filter_config)
                                if reason is not None:
                                    _record_excluded(excluded, reason)
                                else:
                                    total += 1
                            else:
                                total += 1
                        elif child is not None:
                            if filtering:
                                reason = _exclusion_reason(resolved, None, is_file=False, config=filter_config)
                                if reason is not None:
                                    _record_excluded(excluded, reason)
                                else:
                                    if _identity(target) in active:
                                        raise SkipLink("cycle")
                                    total += _scan(
                                        child, resolved, child_logical, roots, active, skipped, filter_config, excluded,
                                    )
                            else:
                                if _identity(target) in active:
                                    raise SkipLink("cycle")
                                total += _scan(
                                    child, resolved, child_logical, roots, active, skipped, filter_config, excluded,
                                )
                    _same_entry(directory, entry.name, metadata)
                except SkipLink as error:
                    reason = str(error)
                    skipped[reason] = skipped.get(reason, 0) + 1
    after = os.fstat(directory)
    if (before.st_mtime_ns, before.st_ctime_ns) != (after.st_mtime_ns, after.st_ctime_ns):
        raise ScanError("directory_changed")
    return total


def count(
    root: str,
    path: str,
    skipped: dict | None = None,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    ignore_paths: tuple[str, ...] | list[str] = (),
    exclude_skills_local: bool = False,
    rule_roots: tuple[tuple[Path, str], ...] | None = None,
    excluded: dict | None = None,
) -> int:
    """Count logical entries; skip abnormal links and excluded subtrees inside allowed roots."""
    if not path.strip() or "\x00" in path or len(path) > 4096:
        raise ScanError("invalid_path")
    if type(exclude_skills_local) is not bool:
        raise ScanError("invalid_ignore_path")
    trusted = Path(root)
    requested = Path(path)
    # 以下为安全注释COSEC：只接受引擎根内路径，禁止父级引用；不使用 resolve 后绝对重开。
    if not trusted.is_absolute() or ".." in trusted.parts:
        raise ScanError("path_forbidden")
    if ".." in requested.parts:
        raise ScanError("path_forbidden")
    roots = (trusted, trusted.parent / "openclawExt") if allowed_roots is None else allowed_roots
    # COSEC: only the composition root grants scan boundaries; never widen them.
    if not roots or any(not item.is_absolute() or item == Path("/") or ".." in item.parts for item in roots):
        raise ScanError("path_forbidden")
    rule_set = _compile_ignore_rules(ignore_paths)
    compiled_rule_roots = _compile_rule_roots(rule_roots, trusted)
    filter_config = _FilterConfig(
        rule_set=rule_set,
        rule_roots=compiled_rule_roots,
        allowed_roots=roots,
        exclude_skills_local=exclude_skills_local,
    )
    requested = requested if requested.is_absolute() else trusted / requested
    if not any(requested.is_relative_to(allowed) for allowed in roots):
        raise ScanError("path_forbidden")
    if skipped is None:
        skipped = {}
    if excluded is None:
        excluded = {}
    scanning = False
    try:
        with _resolve(requested, roots) as (directory, metadata, physical):
            if directory is None:
                raise ScanError("not_directory")
            if filter_config.enabled:
                reason = _exclusion_reason(requested, physical, is_file=False, config=filter_config)
                if reason is not None:
                    _record_excluded(excluded, reason)
                    return 0
            scanning = True
            return _scan(directory, physical, requested, roots, set(), skipped, filter_config, excluded)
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


def _load_stdin_config() -> tuple[list[str], bool, tuple[tuple[Path, str], ...] | None]:
    raw = sys.stdin.buffer.read(MAX_CONFIG_STDIN_BYTES + 1)
    if len(raw) > MAX_CONFIG_STDIN_BYTES:
        raise ScanError("invalid_ignore_path")
    try:
        config_data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ScanError("invalid_ignore_path") from None
    if not isinstance(config_data, dict):
        raise ScanError("invalid_ignore_path")
    ignore_paths = config_data.get("ignore_paths", [])
    exclude_skills_local = config_data.get("exclude_skills_local", False)
    if type(exclude_skills_local) is not bool:
        raise ScanError("invalid_ignore_path")
    raw_rule_roots = config_data.get("rule_roots")
    rule_roots = None
    if raw_rule_roots is not None:
        if not isinstance(raw_rule_roots, list):
            raise ScanError("invalid_ignore_path")
        parsed: list[tuple[Path, str]] = []
        for pair in raw_rule_roots:
            if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str) or not isinstance(pair[1], str):
                raise ScanError("invalid_ignore_path")
            parsed.append((Path(pair[0]), pair[1]))
        rule_roots = tuple(parsed)
    return ignore_paths, exclude_skills_local, rule_roots


def main() -> None:
    try:
        args = sys.argv[1:]
        if len(args) < 2:
            raise ValueError("missing arguments")
        root_arg, path_arg = args[0], args[1]
        rest = args[2:]
        use_stdin = False
        if rest and rest[-1] == "--config-stdin":
            use_stdin = True
            rest = rest[:-1]
        if len(rest) > 1:
            raise ValueError("unexpected arguments")
        roots = tuple(Path(item) for item in json.loads(rest[0])) if rest else None
        ignore_paths: list[str] | tuple[str, ...] = ()
        exclude_skills_local = False
        rule_roots = None
        if use_stdin:
            ignore_paths, exclude_skills_local, rule_roots = _load_stdin_config()
        skipped = {}
        excluded = {}
        total = count(
            root_arg,
            path_arg,
            skipped,
            allowed_roots=roots,
            ignore_paths=ignore_paths,
            exclude_skills_local=exclude_skills_local,
            rule_roots=rule_roots,
            excluded=excluded,
        )
        result = {"file_count": total}
        if skipped:
            result["skipped_links"] = skipped
        if excluded:
            result["excluded_entries"] = excluded
    except ScanError as error:
        result = {"error": str(error)}
    except Exception:
        # 以下为安全注释COSEC：IPC 和日志都不输出原始异常或文件系统内部路径。
        result = {"error": "scan_failed"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
