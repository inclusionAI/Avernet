"""Dump the public ``/openapi/v1`` description as the gateway's pinned artifact.

Run in CI on release: it produces the backend's *published description* (the
public surface only), which the gateway consumes to generate its served doc.
Deterministic (sorted keys) so drift/compat diffs are stable.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

_PUBLIC_BASE = "/openapi/v1"


def build_public_openapi(path_prefix: str = _PUBLIC_BASE) -> dict[str, Any]:
    """The backend's OpenAPI narrowed to the public ``path_prefix`` surface.

    ``path_prefix`` is typically ``/openapi/v1`` (legacy single-domain dump) or
    a more specific prefix such as ``/openapi/v1/bots`` when the gateway wants
    per-domain schema artifacts.

    Both ``paths`` and ``components`` are narrowed: paths to the prefix and
    components to only those transitively referenced by those paths. Keeping the
    whole app's components would drag every legacy/internal schema into the
    published artifact and make the compat gate block on purely-internal changes.
    """
    # Imported lazily: importing the app builds the whole DI container.
    from agentclaw.community.adapters.http.app import app

    spec = app.openapi()
    public_paths = {
        path: item
        for path, item in spec.get("paths", {}).items()
        if path.startswith(path_prefix)
    }
    out = {
        key: value for key, value in spec.items() if key not in ("paths", "components")
    }
    out["paths"] = public_paths
    components = _prune_components(spec.get("components") or {}, public_paths)
    if components:
        out["components"] = components
    return out


def build_contract_openapi() -> dict[str, Any]:
    """CI-only route view, including schema-hidden HTTP operations.

    This exporter also runs against the base revision's app via PYTHONPATH.
    Never publish this view as the gateway artifact.
    """
    from copy import deepcopy

    from agentclaw.community.adapters.http.app import app

    spec = deepcopy(app.openapi())
    spec["x-e2e-app"] = "backend"
    spec["paths"] = {
        path: item for path, item in spec.get("paths", {}).items()
        if any(path == prefix or path.startswith(prefix + "/")
               for prefix in ("/openapi/v1", "/api"))
    }
    from fastapi import routing

    # FastAPI >=0.138 stores include_router lazily; older releases are flat.
    iterate = getattr(routing, "iter_route_contexts", iter)
    for route in iterate(app.routes):
        path = getattr(route, "path", "")
        if not (path == "/api" or path.startswith("/api/")):
            continue
        if getattr(route, "include_in_schema", True):
            continue
        for method in getattr(route, "methods", ()):
            spec["paths"].setdefault(path, {}).setdefault(method.lower(), {
                "x-e2e-schema-hidden": True,
                "responses": {"200": {"description": "Schema-hidden runtime route"}},
            })
    return spec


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
    # Any component-ref-shaped string counts (``$ref`` values, discriminator
    # mappings, …) — over-inclusion is safe; a missed ref would dangle.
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


def dump_openapi(target: str | Path, *, path_prefix: str = _PUBLIC_BASE) -> dict[str, Any]:
    """Write the public description to *target* (deterministic JSON)."""
    spec = build_public_openapi(path_prefix=path_prefix)
    Path(target).write_text(
        json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False),
        encoding="utf-8",
    )
    return spec


if __name__ == "__main__":  # pragma: no cover - CLI entry for CI
    parser = argparse.ArgumentParser(description="Dump backend public OpenAPI")
    parser.add_argument("dest", nargs="?", default="bots.openapi.json", help="output file")
    parser.add_argument(
        "--path-prefix",
        default=_PUBLIC_BASE,
        help="only keep paths starting with this prefix",
    )
    parser.add_argument(
        "--contract-prefixes", action="store_true",
        help="CI-only /openapi/v1 + /api contract view (including hidden HTTP routes)",
    )
    args = parser.parse_args()
    if args.contract_prefixes:
        Path(args.dest).write_text(
            json.dumps(build_contract_openapi(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
    else:
        dump_openapi(args.dest, path_prefix=args.path_prefix)
    print(f"wrote public OpenAPI to {args.dest}")
