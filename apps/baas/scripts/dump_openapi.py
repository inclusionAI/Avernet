"""Dump public BaaS HTTP operations or the gateway chat artifact.

Run in CI on release: it produces the BaaS *published description* (the public
surface only), which the gateway consumes to generate its served doc.
Deterministic (sorted keys) so drift/compat diffs are stable.
"""

from __future__ import annotations

import argparse
import json
import os
import warnings
from copy import deepcopy
from pathlib import Path
from typing import Any

_PUBLIC_BASE = "/openapi/v1/chat"


def build_public_openapi(*, gateway_chat: bool = True) -> dict[str, Any]:
    """Describe public HTTP routes and their referenced schemas."""
    # Imported lazily: importing the app builds the whole DI container.
    from secbaas.community.adapters.web.app import app

    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message="Duplicate Operation ID .*", category=UserWarning
        )
        spec = app.openapi()
    public_paths = {
        path: deepcopy(item)
        for path, item in spec.get("paths", {}).items()
        if (
            path.startswith(_PUBLIC_BASE)
            if gateway_chat
            else not path.startswith("/internal/")
        )
    }
    for methods in public_paths.values():
        operations = {
            method: item
            for method, item in methods.items()
            if isinstance(item, dict) and "operationId" in item
        }
        ids = [item["operationId"] for item in operations.values()]
        # FastAPI chooses a method suffix from a set for multi-method routes.
        # Stabilize each operation ID without changing the served app.
        for method, item in operations.items():
            if ids.count(item["operationId"]) > 1:
                item["operationId"] = (
                    item["operationId"].rsplit("_", 1)[0] + "_" + method
                )
    out = {
        key: value for key, value in spec.items() if key not in ("paths", "components")
    }
    out["paths"] = public_paths
    components = _prune_components(spec.get("components") or {}, public_paths)
    if components:
        out["components"] = components
    return out


def _prune_components(
    components: dict[str, Any], kept_paths: dict[str, Any]
) -> dict[str, Any]:
    """Keep only components transitively referenced by *kept_paths*."""
    needed: set[str] = set()
    frontier: set[str] = set()
    _collect_refs(kept_paths, frontier)
    while frontier:
        ref = frontier.pop()
        if ref in needed:
            continue
        needed.add(ref)
        target = _resolve_ref(components, ref)
        if target is not None:
            sub: set[str] = set()
            _collect_refs(target, sub)
            frontier |= sub - needed

    pruned: dict[str, Any] = {}
    for ref in needed:
        section, name = _ref_parts(ref)
        if section is None or name is None:
            continue
        section_map = components.get(section)
        if isinstance(section_map, dict) and name in section_map:
            pruned.setdefault(section, {})[name] = section_map[name]
    return pruned


def _collect_refs(node: Any, acc: set[str]) -> None:
    if isinstance(node, dict):
        for value in node.values():
            _collect_refs(value, acc)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, acc)
    elif isinstance(node, str) and node.startswith("#/components/"):
        acc.add(node)


def _ref_parts(ref: str) -> tuple[str | None, str | None]:
    parts = ref.split("/")
    if len(parts) < 4 or parts[0] != "#" or parts[1] != "components":
        return None, None
    return parts[2], "/".join(parts[3:])


def _resolve_ref(components: dict[str, Any], ref: str) -> Any:
    section, name = _ref_parts(ref)
    if section is None or name is None:
        return None
    section_map = components.get(section)
    return section_map.get(name) if isinstance(section_map, dict) else None


def dump_openapi(target: str | Path, *, gateway_chat: bool = True) -> dict[str, Any]:
    """Write the public description to *target* (deterministic JSON)."""
    spec = build_public_openapi(gateway_chat=gateway_chat)
    Path(target).write_text(
        json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    return spec


if __name__ == "__main__":  # pragma: no cover - CLI entry for CI
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "dest", nargs="?", default="baas.openapi.json", help="output file"
    )
    parser.add_argument(
        "--gateway-chat",
        action="store_true",
        help="export only the gateway chat contract",
    )
    args = parser.parse_args()
    # Use checked-in defaults regardless of the working directory or local overlays.
    os.environ["SOFAPY_CONFIG_PATH"] = str(
        Path(__file__).resolve().parents[1] / "configs"
    )
    for name in (
        "SOFAPY_CONFIG_OVERLAY",
        "COMMUNITY_DEPLOY",
        "SERVER_ENV",
        "BAAS_DEPLOY_TENANT",
    ):
        os.environ.pop(name, None)
    dump_openapi(args.dest, gateway_chat=args.gateway_chat)
    print(f"wrote public BaaS OpenAPI to {args.dest}")
