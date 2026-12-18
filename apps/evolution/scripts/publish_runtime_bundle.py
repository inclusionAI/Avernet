#!/usr/bin/env python3
"""Package, hash, and optionally upload an OSS pure-Python runtime overlay for ``mount_v1``.

Lets RSI upgrade ``avernet_evolution`` (and ``avernet_genome``) via read-only OSS mounts
(e.g. ``/mnt/rsi/shared/runtime/<version>/<sha256>``) without rebuilding the static CA-enabled
sandbox base image.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from avernet_evolution.plugins.plugin_bundle import stage_runtime_bundle


def _default_package_dirs(repo_root: Path) -> list[Path]:
    dirs = [repo_root / "apps/evolution/src/avernet_evolution"]
    genome_dir = repo_root / "packages/genome-contracts/src/avernet_genome"
    if (genome_dir / "__init__.py").is_file():
        dirs.append(genome_dir)
    return dirs


def _build_runtime_uri(oss_prefix: str, version: str, runtime_sha256: str) -> str:
    digest_hex = runtime_sha256.removeprefix("sha256:")
    safe_ver = version.strip("/")
    return f"{oss_prefix.rstrip('/')}/{safe_ver}/{digest_hex}"


def _upload_with_ossutil(staging_dir: Path, runtime_uri: str, ossutil_bin: str) -> None:
    cmd = [ossutil_bin, "cp", "-r", "-f", f"{staging_dir}/", f"{runtime_uri.rstrip('/')}/"]
    subprocess.run(cmd, check=True)


def publish_runtime(
    *,
    package_dirs: list[Path],
    version: str,
    oss_prefix: str | None = None,
    ossutil_bin: str = "ossutil",
    dry_run: bool = False,
) -> dict:
    if not version.strip() or "/" in version or ".." in version:
        raise ValueError(f"invalid runtime version label: {version!r}")
    with tempfile.TemporaryDirectory(prefix="rsi-runtime-stage-") as tmp:
        staging_dir = Path(tmp) / "runtime"
        runtime_sha256, file_count = stage_runtime_bundle(package_dirs, staging_dir)
        digest_hex = runtime_sha256.removeprefix("sha256:")
        runtime_rel_dir = f"runtime/{version.strip()}/{digest_hex}"
        runtime_uri = (
            _build_runtime_uri(oss_prefix, version.strip(), runtime_sha256)
            if oss_prefix
            else f"local://{runtime_rel_dir}"
        )

        if not dry_run:
            if not oss_prefix:
                raise ValueError("--oss-prefix is required when not using --dry-run")
            _upload_with_ossutil(staging_dir, runtime_uri, ossutil_bin)

        return {
            "kind": "runtime",
            "version": version.strip(),
            "packages": [p.resolve().name for p in package_dirs],
            "runtime_uri": runtime_uri,
            "runtime_overlay_rel_dir": runtime_rel_dir,
            "runtime_overlay_sha256": runtime_sha256,
            "file_count": file_count,
            "dry_run": dry_run,
        }


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[3]
    parser = argparse.ArgumentParser(
        description="Publish a verified OSS pure-Python runtime overlay for RSI mount_v1."
    )
    parser.add_argument("--version", required=True, help="Runtime version tag, e.g. 0.1.0-20261215")
    parser.add_argument(
        "--package-dir",
        action="append",
        type=Path,
        default=None,
        help="Explicit package directory to include (repeatable; defaults to avernet_evolution + avernet_genome)",
    )
    parser.add_argument(
        "--oss-prefix",
        default=None,
        help="OSS prefix, e.g. oss://<bucket>/rsi/shared/runtime",
    )
    parser.add_argument("--ossutil", default="ossutil", help="Path to ossutil binary")
    parser.add_argument("--dry-run", action="store_true", help="Stage and hash only; do not upload")
    args = parser.parse_args(argv)

    package_dirs = args.package_dir if args.package_dir else _default_package_dirs(repo_root)
    receipt = publish_runtime(
        package_dirs=package_dirs,
        version=args.version,
        oss_prefix=args.oss_prefix,
        ossutil_bin=args.ossutil,
        dry_run=args.dry_run,
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
