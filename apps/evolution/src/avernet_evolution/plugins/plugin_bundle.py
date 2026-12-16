"""Deterministic content hashing, staging, and fail-closed loading for Tier 1 mounted plugin bundles."""

from __future__ import annotations

import hashlib
import hmac
import importlib
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.strategy_sdk import EvolutionStrategy

from .entrypoint import image_strategy

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_STAGE_SKIP_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".git"})
_STAGE_SKIP_FILES = frozenset({".DS_Store"})
_STAGE_SKIP_SUFFIXES = frozenset({".pyc", ".pyo"})


def compute_bundle_sha256(plugin_dir: Path) -> str:
    """Compute a deterministic SHA-256 over every regular file in ``plugin_dir``.

    Fail-closed: refuses symlinks, bytecode caches, and empty directories so no unhashed
    artifact can be smuggled into ``/mnt/rsi/plugin``.
    """

    root = plugin_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"plugin bundle directory does not exist: {plugin_dir}")

    entries: list[tuple[str, Path]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink forbidden in plugin bundle: {path.relative_to(root).as_posix()}")
        rel_parts = path.relative_to(root).parts
        if any(part in _STAGE_SKIP_DIRS for part in rel_parts):
            raise ValueError(f"cache or vcs directory forbidden in plugin bundle: {'/'.join(rel_parts)}")
        if path.is_dir():
            continue
        if path.suffix in _STAGE_SKIP_SUFFIXES or path.name in _STAGE_SKIP_FILES:
            raise ValueError(f"unclean file forbidden in plugin bundle: {'/'.join(rel_parts)}")
        if not path.is_file():
            raise ValueError(f"non-regular file forbidden in plugin bundle: {'/'.join(rel_parts)}")
        entries.append((path.relative_to(root).as_posix(), path))

    if not entries:
        raise ValueError("plugin bundle directory is empty")

    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    for rel_posix, file_path in entries:
        data = file_path.read_bytes()
        file_sha = hashlib.sha256(data).hexdigest()
        digest.update(f"{rel_posix}\0{len(data)}\0{file_sha}\n".encode())
    return "sha256:" + digest.hexdigest()


def stage_plugin_bundle(source_dir: Path, staging_dir: Path) -> tuple[StrategyImageManifest, str, int]:
    """Copy clean plugin files into ``staging_dir``, validate ``strategy.json``, and hash the bundle."""

    src = source_dir.resolve()
    if not src.is_dir():
        raise ValueError(f"plugin source directory does not exist: {source_dir}")
    manifest_src = src / "strategy.json"
    if not manifest_src.is_file():
        raise ValueError(f"strategy.json missing in {source_dir}")
    manifest = StrategyImageManifest.model_validate_json(manifest_src.read_bytes())

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    for path in sorted(src.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink forbidden in plugin source: {path.relative_to(src).as_posix()}")
        rel = path.relative_to(src)
        if any(part in _STAGE_SKIP_DIRS for part in rel.parts):
            continue
        if path.is_dir():
            continue
        if (
            path.name in _STAGE_SKIP_FILES
            or path.suffix in _STAGE_SKIP_SUFFIXES
            or path.name.startswith("Dockerfile")
        ):
            continue
        dest = staging_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        copied += 1

    bundle_sha256 = compute_bundle_sha256(staging_dir)
    return manifest, bundle_sha256, copied


def verify_plugin_bundle(plugin_dir: Path, expected_sha256: str) -> StrategyImageManifest:
    """Verify mounted bundle integrity against ``expected_sha256`` and parse ``strategy.json``."""

    if not _SHA256_RE.fullmatch(expected_sha256):
        raise ValueError(f"invalid expected plugin_sha256: {expected_sha256!r}")
    actual_sha256 = compute_bundle_sha256(plugin_dir)
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise ValueError(f"plugin bundle sha256 mismatch: expected {expected_sha256}, got {actual_sha256}")
    manifest_path = plugin_dir.resolve() / "strategy.json"
    if not manifest_path.is_file():
        raise ValueError("strategy.json missing in mounted plugin bundle")
    return StrategyImageManifest.model_validate_json(manifest_path.read_bytes())


def load_mounted_strategy(
    plugin_dir: Path,
    expected_sha256: str,
    expected_ref: str,
) -> tuple[StrategyImageManifest, Callable[[], EvolutionStrategy]]:
    """Verify a read-only mounted Tier 1 plugin bundle and load its strategy factory."""

    manifest = verify_plugin_bundle(plugin_dir, expected_sha256)
    if manifest.ref != expected_ref:
        raise ValueError("mismatched strategy manifest ref")
    resolved_str = str(plugin_dir.resolve())
    if resolved_str not in sys.path:
        sys.path.insert(0, resolved_str)
    importlib.invalidate_caches()
    raw_factory = image_strategy(manifest)[manifest.ref]

    def _no_bytecode_factory() -> EvolutionStrategy:
        prev = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            return raw_factory()
        finally:
            sys.dont_write_bytecode = prev

    return manifest, _no_bytecode_factory


def stage_runtime_bundle(package_dirs: Sequence[Path], staging_dir: Path) -> tuple[str, int]:
    """Copy clean pure-Python runtime packages into ``staging_dir`` and return ``(sha256, file_count)``."""

    if not package_dirs:
        raise ValueError("package_dirs must contain at least one package directory")

    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)

    copied = 0
    seen_names: set[str] = set()
    for pkg_dir in package_dirs:
        src = pkg_dir.resolve()
        if not src.is_dir() or not (src / "__init__.py").is_file():
            raise ValueError(f"runtime package directory missing __init__.py: {pkg_dir}")
        pkg_name = src.name
        if pkg_name in seen_names:
            raise ValueError(f"duplicate runtime package name: {pkg_name!r}")
        seen_names.add(pkg_name)

        dest_pkg = staging_dir / pkg_name
        for path in sorted(src.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"symlink forbidden in runtime source: {path.relative_to(src).as_posix()}")
            rel = path.relative_to(src)
            if any(part in _STAGE_SKIP_DIRS for part in rel.parts):
                continue
            if path.is_dir():
                continue
            if (
                path.name in _STAGE_SKIP_FILES
                or path.suffix in _STAGE_SKIP_SUFFIXES
                or path.name.startswith("Dockerfile")
            ):
                continue
            dest = dest_pkg / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            copied += 1

    if "avernet_evolution" not in seen_names:
        raise ValueError("runtime bundle must include the 'avernet_evolution' package")
    bundle_sha256 = compute_bundle_sha256(staging_dir)
    return bundle_sha256, copied


def verify_runtime_bundle(runtime_dir: Path, expected_sha256: str) -> Path:
    """Verify a read-only mounted OSS runtime overlay against ``expected_sha256``."""

    if not _SHA256_RE.fullmatch(expected_sha256):
        raise ValueError(f"invalid expected runtime_sha256: {expected_sha256!r}")
    root = runtime_dir.resolve()
    if not (root / "avernet_evolution" / "__init__.py").is_file():
        raise ValueError("avernet_evolution/__init__.py missing in mounted runtime overlay")
    actual_sha256 = compute_bundle_sha256(root)
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise ValueError(f"runtime bundle sha256 mismatch: expected {expected_sha256}, got {actual_sha256}")
    return root
