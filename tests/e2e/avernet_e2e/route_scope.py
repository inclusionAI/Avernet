"""App-qualified HTTP route identities shared by the E2E hard gates."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
CONTRACT_PREFIXES = ("/openapi/v1", "/api")
Route = tuple[str, str]


def in_scope(path: str) -> bool:
    return any(
        path == prefix or path.startswith(prefix + "/") for prefix in CONTRACT_PREFIXES
    )


def normalize_route(route: str) -> str:
    parts = route.strip().split(None, 1)
    if len(parts) != 2:
        return route.strip()
    return (
        parts[0].upper() + " " + re.sub(r"\{[^}]+\}", "{}", parts[1].split("?", 1)[0])
    )


def spec_app(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    explicit = data.get("x-e2e-app")
    if explicit is not None:
        if explicit not in {"backend", "baas"}:
            raise ValueError(f"Unsupported x-e2e-app in {path}: {explicit}")
        return explicit
    # Compatibility with pre-metadata dumps and existing local invocations.
    title = str(data.get("info", {}).get("title", "")).lower()
    return "baas" if "baas" in path.name.lower() or "baas" in title else "backend"


def qualified_routes(specs: Iterable[Path]) -> set[Route]:
    routes: set[Route] = set()
    for spec in specs:
        app = spec_app(spec)
        data = json.loads(spec.read_text(encoding="utf-8"))
        for path, methods in data.get("paths", {}).items():
            if not isinstance(methods, dict) or (
                app == "backend" and not in_scope(path)
            ):
                continue
            routes.update(
                (app, normalize_route(f"{method} {path}"))
                for method in methods
                if method.lower() in HTTP_METHODS
            )
    return routes
