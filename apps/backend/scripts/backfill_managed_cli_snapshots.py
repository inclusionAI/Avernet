#!/usr/bin/env python3
"""Backfill market CLI snapshots from offline NAS and bot-data mounts."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import stat
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from tarfile import TarError
from tempfile import TemporaryDirectory

# Run directly from the public checkout, without installing either application.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "engine/adapter/src"))

from engine.community.config import ACLI_INSTALL_DIR, ACLI_LEGACY_INSTALL_DIR
from engine.community.core.acli.legacy import cleanup_legacy, merge_legacy
from engine.community.core.acli.runner import AcliError, validate_name
from engine.community.core.acli.snapshot import publish_snapshot

LEGACY_ROOT = Path(ACLI_LEGACY_INSTALL_DIR).parent
INSTALL_ROOT = Path(ACLI_INSTALL_DIR).parent
POINTER = "cli-bundle.json"
PATH_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9._-]*"
ARCA_COMPONENT = r"[A-Za-z0-9][A-Za-z0-9.-]*"
ARCA_ENGINES = ("openclaw", "claude_code", "aicoding", "hermes", "moltis", "teclaw", "deepseek_harness")


def _bot_homes(nas_root: Path) -> Iterator[Path]:
    def raise_walk_error(error: OSError) -> None:
        raise error

    for directory, children, files in os.walk(nas_root, onerror=raise_walk_error):
        if LEGACY_ROOT.name in children or LEGACY_ROOT.name in files:
            yield Path(directory)
            children.clear()
        else:
            children.sort()


def _relative_path(value: str) -> Path:
    if not isinstance(value, str) or not all(
        re.fullmatch(PATH_COMPONENT, part) for part in value.split("/")
    ):
        raise ValueError("mapping paths must be relative and contain only safe components")
    return Path(value)


def _unique_mapping(pairs: Iterable[tuple[str, str]]) -> dict[Path, Path]:
    mapping = {}
    for source, destination in pairs:
        nas_rel, oss_rel = _relative_path(source), _relative_path(destination)
        if nas_rel in mapping:
            raise ValueError(f"duplicate NAS mapping for {nas_rel}")
        if len(oss_rel.parts) != 2:
            raise ValueError("OSS mapping must use <entity_type>_<entity_id>/<bot_id>")
        mapping[nas_rel] = oss_rel
    return mapping


def _read_mapping(path: Path) -> dict[Path, Path]:
    with path.open(encoding="utf-8", newline="") as stream:
        if path.suffix.lower() == ".json":
            mapping = json.load(stream, object_pairs_hook=_unique_mapping)
            if not isinstance(mapping, dict):
                raise ValueError("JSON mapping must be an object of NAS paths to OSS bot paths")
            return mapping
        if path.suffix.lower() == ".csv":
            reader = csv.reader(stream, strict=True)
            if next(reader, None) != ["nas_rel", "oss_rel"]:
                raise ValueError("CSV mapping must have nas_rel,oss_rel headers")
            return _unique_mapping(reader)
    raise ValueError("mapping file must end in .json or .csv")


def _oss_snapshot_path(relative: Path, args: argparse.Namespace, mapping: dict[Path, Path] | None) -> Path:
    engine = args.engine or "openclaw"
    if mapping is not None:
        if relative not in mapping:
            raise ValueError("no explicit OSS mapping for NAS bot home")
        bot_path = mapping[relative]
    elif args.layout == "arca-nas":
        # Newly allocated Bot IDs end in YYYYMMDD_<8 lowercase alphanumerics>.
        # Match known engines so an ambiguous owner ID cannot be split at an
        # underscore and interpreted as an arbitrary engine.
        engines = re.escape(args.engine) if args.engine else "|".join(ARCA_ENGINES)
        match = re.fullmatch(
            rf"{ARCA_COMPONENT}_({ARCA_COMPONENT})_({ARCA_COMPONENT})_"
            rf"({engines})_([0-9]{{8}}_[a-z0-9]{{8}})",
            relative.name,
        )
        if match is None:
            raise ValueError("cannot parse ARCA NAS bot home; check --engine or supply --mapping-file")
        entity_type, entity_id, engine, bot_id = match.groups()
        bot_path = Path(f"{entity_type}_{entity_id}") / bot_id
    else:
        if len(relative.parts) != 2:
            raise ValueError("cannot map NAS bot home; select --layout arca-nas or supply --mapping-file")
        bot_path = _relative_path(relative.as_posix())
    return bot_path / "cli/draft" / engine


def _backfill_bot(bot_home: Path, target: Path, args: argparse.Namespace) -> str:
    if target.resolve() != target:
        raise ValueError("snapshot destination has a symlinked component")
    pointer = target / POINTER
    if pointer.exists() or pointer.is_symlink():
        if not stat.S_ISREG(pointer.lstat().st_mode):
            raise ValueError("snapshot pointer must be a regular file")
        if not args.force:
            return "skipped_existing"

    legacy = bot_home / LEGACY_ROOT.name
    if not stat.S_ISDIR(legacy.lstat().st_mode):
        raise ValueError("legacy install root must be a directory")

    with TemporaryDirectory(prefix="managed-cli-backfill-") as staging:
        root = Path(staging) / "install"
        root.mkdir()
        tools = merge_legacy(
            root, legacy, recorded_source=LEGACY_ROOT, recorded_destination=INSTALL_ROOT,
            skip_protected=True,
        )
        active_tools = [tool for tool in tools if tool.record.suffix == ".json"]
        codes = [validate_name(tool.data["name"]) for tool in active_tools]
        if not codes:
            return "skipped_empty"
        if len(codes) != len(set(codes)):
            raise ValueError("duplicate market CLI name in legacy ledger")
        destination = Path(staging) / "dry-run" if args.dry_run else target
        payload = publish_snapshot(root, destination, codes)
        if not args.dry_run and args.clean_legacy:
            if pointer.read_text(encoding="utf-8") != payload:
                raise OSError("snapshot pointer did not match after publication")
            cleanup_legacy(legacy, active_tools, strict=True)
    return "migrated"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nas-root", type=Path, required=True, help="NAS tree containing Bot home directories")
    parser.add_argument("--oss-root", type=Path, required=True, help="mounted bot-data tree")
    parser.add_argument("--engine", help="Draft engine (read from ARCA NAS name, otherwise defaults to openclaw)")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--layout", choices=("relative", "arca-nas"), default="relative")
    layout.add_argument("--mapping-file", type=Path, help="JSON or CSV mapping of NAS paths to OSS bot paths")
    parser.add_argument("--dry-run", action="store_true", help="validate and count would-be migrations without modifying mounts")
    parser.add_argument("--force", action="store_true", help="replace an existing Draft snapshot")
    parser.add_argument("--clean-legacy", action="store_true", help="remove migrated market CLI files after pointer readback")
    args = parser.parse_args(argv)
    if args.engine is not None and re.fullmatch(r"[A-Za-z0-9_-]+", args.engine) is None:
        parser.error("--engine must be a single engine name")
    nas_root = args.nas_root.resolve()
    oss_root = args.oss_root.resolve()
    if not nas_root.is_dir():
        parser.error("--nas-root must be a directory")
    if oss_root.exists() and not oss_root.is_dir():
        parser.error("--oss-root must be a directory")
    if oss_root.is_relative_to(nas_root) or nas_root.is_relative_to(oss_root):
        parser.error("--nas-root and --oss-root must be disjoint")
    mapping = None
    if args.mapping_file is not None:
        try:
            mapping = _read_mapping(args.mapping_file)
        except (OSError, ValueError, csv.Error) as error:
            parser.error(str(error))

    stats = dict(scanned=0, migrated=0, skipped_existing=0, skipped_empty=0, failed=0)
    destinations: dict[Path, list[Path]] = {}

    def mark_failed(bot_home: Path, error: str) -> None:
        stats["failed"] += 1
        print(json.dumps({"bot_rel": str(bot_home.relative_to(nas_root)), "error": error}), file=sys.stderr)

    try:
        for bot_home in _bot_homes(nas_root):
            stats["scanned"] += 1
            try:
                oss_path = _oss_snapshot_path(bot_home.relative_to(nas_root), args, mapping)
            except ValueError as error:
                mark_failed(bot_home, str(error))
                continue
            target = oss_root / oss_path
            destinations.setdefault(target, []).append(bot_home)
    except OSError as error:
        print(json.dumps({"scan_error": str(error)}), file=sys.stderr)
        print(json.dumps(stats))
        return 1
    for target, bot_homes in list(destinations.items()):
        if len(bot_homes) != 1:
            for bot_home in bot_homes:
                mark_failed(bot_home, "multiple NAS bot homes map to the same OSS destination")
            del destinations[target]
    if args.clean_legacy and stats["failed"]:
        print(json.dumps({"error": "--clean-legacy refused because the NAS to OSS mapping failed"}), file=sys.stderr)
        print(json.dumps(stats))
        return 1
    for target, (bot_home,) in destinations.items():
        try:
            outcome = _backfill_bot(bot_home, target, args)
        except (AcliError, OSError, ValueError, TypeError, RuntimeError, KeyError, AttributeError, TarError) as error:
            mark_failed(bot_home, str(error))
        else:
            stats[outcome] += 1
    print(json.dumps(stats))
    return int(stats["failed"] > 0)


if __name__ == "__main__":
    sys.exit(main())
