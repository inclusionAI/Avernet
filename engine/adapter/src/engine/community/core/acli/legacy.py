"""Relocate only the artifacts owned by the old market acli ledger."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("engine.acli")
_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_PACKAGE = re.compile(rf"(?:@{_COMPONENT}/)?{_COMPONENT}")
LEDGER = Path("acli-home/.acli/tools/records")


@dataclass(frozen=True, slots=True)
class _LegacyTool:
    record: Path
    data: dict[str, Any]
    paths: tuple[Path, ...]
    protected: bool


def _within(root: Path, relative: Path) -> Path:
    path = root / relative
    if path.parent.resolve() != root.resolve() / relative.parent:
        raise ValueError("market CLI path has a symlinked parent")
    return path


def _records(directory: Path, pattern: str = "*.json") -> Iterator[tuple[Path, dict[str, Any]]]:
    for path in sorted(directory.glob(pattern)):
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("invalid market CLI ledger record")
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise ValueError("invalid market CLI ledger record")
        yield path, record


def _owned_paths(
    root: Path, data: dict[str, Any], *, already_local: bool, recorded_root: Path,
) -> tuple[Path, ...]:
    name, command = data.get("name"), data.get("command")
    if any(not isinstance(value, str) or not re.fullmatch(_COMPONENT, value) for value in (name, command)):
        raise ValueError("invalid name in legacy market CLI ledger")
    entrypoint = Path("bin") / command
    install_path = data.get("installPath")
    if install_path and install_path not in (str(root / entrypoint), str(recorded_root / entrypoint)):
        raise ValueError("legacy market CLI install path does not match its command")
    product = data.get("installedProduct") or {}
    method = data.get("installMethod")
    if method == "binary_copy" and install_path:
        binary = _within(root, entrypoint)
        if not binary.exists() and not binary.is_symlink() and already_local:
            return ()
        if not stat.S_ISREG(binary.lstat().st_mode):
            raise ValueError("invalid legacy market CLI executable")
        checksum = product.get("checksum")
        if checksum:
            with binary.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != checksum.removeprefix("sha256:"):
                    raise ValueError("legacy market CLI executable does not match its ledger checksum")
        return (entrypoint,)
    if method == "npm_global":
        package_name = product.get("packageName")
        if not isinstance(package_name, str) or not _PACKAGE.fullmatch(package_name):
            raise ValueError("invalid npm package in legacy market CLI ledger")
        package = Path("lib/node_modules") / package_name
        source = _within(root, package)
        if source.is_symlink() or (not source.is_dir() and not already_local):
            raise ValueError("invalid legacy market CLI npm directory")
        bin_dir = _within(root, Path("bin"))
        if bin_dir.is_symlink():
            raise ValueError("invalid legacy market CLI bin directory")
        # npm can install multiple command aliases. Only links into this
        # package belong to the market tool in the shared NAS bin directory.
        links = tuple(
            link.relative_to(root) for link in bin_dir.glob("*")
            if link.is_symlink() and link.resolve().is_relative_to(source.resolve())
        )
        if entrypoint not in links and not already_local:
            raise ValueError("legacy npm CLI command does not link to its package")
        return (package, *links)
    raise ValueError("unsupported legacy market CLI installation method")


def _install_record(root: Path, legacy: Path, tool: _LegacyTool, recorded_root: Path) -> None:
    record = _within(root, LEDGER / tool.record.name)
    if record.exists() or record.is_symlink():
        raise ValueError("legacy market CLI ledger record collides with a local record")
    destinations = tuple(_within(root, relative) for relative in tool.paths)
    for dst in destinations:
        if dst.exists() or dst.is_symlink():
            raise ValueError("legacy market CLI artifact collides with a local artifact")
    created = []
    try:
        for relative, dst in zip(tool.paths, destinations, strict=True):
            src = legacy / relative
            dst.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=dst.parent, prefix=".market-migrate-") as staging:
                temporary = Path(staging) / dst.name
                if src.is_symlink():
                    relocated = root / src.resolve().relative_to(legacy.resolve())
                    temporary.symlink_to(os.path.relpath(relocated, dst.parent))
                elif src.is_dir():
                    shutil.copytree(src, temporary, symlinks=True)
                else:
                    shutil.copy2(src, temporary)
                temporary.replace(dst)
                created.append(dst)
        data = {**tool.data, "installPath": str(recorded_root / "bin" / tool.data["command"])}
        _write_ledger_json(record, data)
    except (OSError, ValueError, RuntimeError):
        for path in reversed(created):
            _remove_artifact(path)
        raise


def merge_legacy(
    root: Path,
    legacy: Path,
    *,
    recorded_source: Path | None = None,
    recorded_destination: Path | None = None,
    skip_protected: bool = False,
    snapshot_committed: bool = False,
) -> list[_LegacyTool]:
    local_names = (
        set() if snapshot_committed
        else {data["name"] for _, data in _records(_within(root, LEDGER / "_").parent)}
    )
    default_records = _within(legacy.parent, Path(".acli/tools/records/_")).parent
    defaults = [data for _, data in _records(default_records)]
    directory = _within(legacy, LEDGER / "_").parent
    records = list(_records(directory))
    defaults.extend(data for _, data in records if data.get("installSource") != "market")
    default_commands = {data.get("command") for data in defaults}
    default_packages = {
        (data.get("installedProduct") or {}).get("packageName") for data in defaults
    }
    tools = []
    for record, data in [*records, *_records(directory, "*.retired")]:
        if data.get("installSource") != "market":
            continue
        if not isinstance(data.get("name"), str) or not isinstance(data.get("command"), str):
            raise ValueError("invalid legacy market CLI ledger entry")
        already_local = snapshot_committed or record.suffix == ".retired" or data["name"] in local_names
        product = data.get("installedProduct") or {}
        protected = data.get("command") in default_commands or (
            bool(product.get("packageName")) and product["packageName"] in default_packages
        )
        if protected and skip_protected:
            continue
        paths = _owned_paths(
            legacy, data, already_local=already_local, recorded_root=recorded_source or legacy,
        )
        protected = protected or any(
            path.parent == Path("bin") and path.name in default_commands for path in paths
        )
        if protected and skip_protected:
            continue
        tool = _LegacyTool(record, data, paths, protected)
        if not already_local:
            _install_record(root, legacy, tool, recorded_destination or root)
            local_names.add(data["name"])
        tools.append(tool)
    return tools


def cleanup_legacy(legacy: Path, tools: list[_LegacyTool], *, strict: bool = False) -> None:
    for tool in tools:
        try:
            # ACLI's authoritative records use *.json. After the snapshot
            # commits, retire the record before deleting its artifacts so an
            # interrupted cleanup cannot re-import a removed tool.
            retired = tool.record.with_suffix(".retired")
            if tool.record != retired:
                tool.record.rename(retired)
            if not tool.protected:
                for relative in reversed(tool.paths):
                    _remove_artifact(_within(legacy, relative))
            _remove_index_entry(retired.parent.parent / "installed.json", tool.data["name"])
            retired.unlink(missing_ok=True)
        except (OSError, ValueError) as error:
            if strict:
                raise
            log.warning("market_cli_legacy_cleanup_failed reason=%s", type(error).__name__)


def _remove_index_entry(index: Path, name: str) -> None:
    try:
        mode = index.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise ValueError("invalid legacy market CLI index")
    data = json.loads(index.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        raise ValueError("invalid legacy market CLI index")
    tools = [
        item for item in data["tools"]
        if not isinstance(item, dict) or (item.get("name"), item.get("installSource")) != (name, "market")
    ]
    if len(tools) != len(data["tools"]):
        _write_ledger_json(index, {**data, "tools": tools})


def _write_ledger_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", prefix=".market-migrate-", delete=False,
    ) as temporary:
        tmp = Path(temporary.name)
        try:
            json.dump(data, temporary)
            temporary.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _remove_artifact(path: Path) -> None:
    if not path.is_symlink() and path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)
