#!/usr/bin/env python3
"""Package, hash, upload, and optionally register a Tier 1 mounted RSI strategy plugin bundle.

Produces a deterministic content hash over every regular file in the staged bundle so the
``mount_v1`` runtime can verify ``/mnt/rsi/plugin`` fail-closed before importing any code.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from avernet_evolution import strategy_release
from avernet_evolution.plugins.plugin_bundle import stage_plugin_bundle


def _build_bundle_uri(oss_prefix: str, plugin_id: str, version: str, bundle_sha256: str) -> str:
    digest_hex = bundle_sha256.removeprefix("sha256:")
    safe_id = plugin_id.strip("/")
    return f"{oss_prefix.rstrip('/')}/{safe_id}/{version}/{digest_hex}"


def _upload_with_ossutil(staging_dir: Path, bundle_uri: str, ossutil_bin: str) -> None:
    cmd = [ossutil_bin, "cp", "-r", "-f", f"{staging_dir}/", f"{bundle_uri.rstrip('/')}/"]
    subprocess.run(cmd, check=True)


def _register_bundle(
    *,
    register_url: str,
    token: str,
    manifest,
    bundle_uri: str,
    bundle_sha256: str,
    base_image: str,
    commit: str,
) -> dict:
    body = strategy_release.descriptor(
        manifest,
        base_image,
        commit,
        bundle_uri=bundle_uri,
        bundle_sha256=bundle_sha256,
    )
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            register_url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=body,
        )
        resp.raise_for_status()
        return resp.json()


def publish_bundle(
    *,
    plugin_dir: Path,
    oss_prefix: str | None = None,
    ossutil_bin: str = "ossutil",
    register_url: str | None = None,
    token_env: str = "RSI_STRATEGY_PUBLISH_TOKEN",
    base_image: str | None = None,
    commit: str | None = None,
    dry_run: bool = False,
) -> dict:
    with tempfile.TemporaryDirectory(prefix="rsi-plugin-stage-") as tmp:
        staging_dir = Path(tmp) / "bundle"
        manifest, bundle_sha256, file_count = stage_plugin_bundle(plugin_dir, staging_dir)
        bundle_uri = (
            _build_bundle_uri(oss_prefix, manifest.id, manifest.version, bundle_sha256)
            if oss_prefix
            else f"local://{manifest.id}/{manifest.version}/{bundle_sha256.removeprefix('sha256:')}"
        )

        if not dry_run:
            if not oss_prefix:
                raise ValueError("--oss-prefix is required when not using --dry-run")
            _upload_with_ossutil(staging_dir, bundle_uri, ossutil_bin)

        registration: dict | None = None
        if register_url and not dry_run:
            token = os.environ.get(token_env, "").strip()
            if not token:
                raise ValueError(f"environment variable {token_env!r} is required for registration")
            if not base_image or not commit:
                raise ValueError("--base-image and --commit are required when registering")
            registration = _register_bundle(
                register_url=register_url,
                token=token,
                manifest=manifest,
                bundle_uri=bundle_uri,
                bundle_sha256=bundle_sha256,
                base_image=base_image,
                commit=commit,
            )

        return {
            "ref": manifest.ref,
            "kind": "strategy",
            "bundle_uri": bundle_uri,
            "bundle_sha256": bundle_sha256,
            "file_count": file_count,
            "dry_run": dry_run,
            "registered": registration is not None,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish a Tier 1 RSI strategy plugin bundle to OSS.")
    parser.add_argument("--plugin-dir", required=True, type=Path, help="Directory containing strategy.json")
    parser.add_argument(
        "--oss-prefix",
        default=None,
        help="Destination OSS prefix (e.g. oss://<bucket>/rsi/plugins/strategy)",
    )
    parser.add_argument("--ossutil-bin", default="ossutil", help="Path to ossutil binary")
    parser.add_argument("--register-url", default=None, help="Optional Backend plugin registration endpoint")
    parser.add_argument(
        "--token-env",
        default="RSI_STRATEGY_PUBLISH_TOKEN",
        help="Env var holding the strategy publish bearer token",
    )
    parser.add_argument(
        "--base-image",
        default=None,
        help="Optional pinned base image digest associated with the bundle release",
    )
    parser.add_argument("--commit", default=None, help="Full git commit hash for registration")
    parser.add_argument("--dry-run", action="store_true", help="Validate and hash only without uploading")
    args = parser.parse_args(argv)

    receipt = publish_bundle(
        plugin_dir=args.plugin_dir,
        oss_prefix=args.oss_prefix,
        ossutil_bin=args.ossutil_bin,
        register_url=args.register_url,
        token_env=args.token_env,
        base_image=args.base_image,
        commit=args.commit,
        dry_run=args.dry_run,
    )
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
