"""Monotonic legacy debt: exact exclusions, enforced domains, shrinking inventory."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from avernet_e2e.domain_registry import DOMAINS, legacy_domain
from avernet_e2e.route_scope import Route, normalize_route

ALLOWED_EXCLUSIONS = frozenset(
    {
        "GET /api/health",
        "POST /api/internal/evolution-publisher/v1/strategies",
        "POST /api/internal/evolution-publisher/v1/evaluators",
    }
)
BASELINE_PATH = "docs/verify/e2e-legacy-api-baseline.json"


def load_baseline(root: Path) -> dict[str, Any]:
    path = root / BASELINE_PATH
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError("legacy baseline requires schema_version=1 object")
    for field in ("enforced_domains", "scope_exclusions", "unindexed_legacy_routes"):
        if not isinstance(data.get(field), list):
            raise ValueError(f"legacy baseline requires {field} list")
    if any(
        not isinstance(value, str)
        for field in ("enforced_domains", "unindexed_legacy_routes")
        for value in data[field]
    ):
        raise ValueError("legacy domain and debt entries must be strings")
    if any(domain not in DOMAINS for domain in data["enforced_domains"]):
        raise ValueError("enforced domain must exist in the explicit registry")
    if any(not isinstance(item, dict) for item in data["scope_exclusions"]):
        raise ValueError("scope exclusion entries must be objects")
    if len(baseline_routes(data)) != len(data["unindexed_legacy_routes"]):
        raise ValueError("duplicate legacy debt operations")
    return data


def baseline_routes(data: dict[str, Any]) -> set[str]:
    return {normalize_route(route) for route in data.get("unindexed_legacy_routes", [])}


def check_baseline_change(root: Path, base_ref: str) -> list[str]:
    proc = subprocess.run(
        ["git", "show", f"{base_ref}:{BASELINE_PATH}"],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    if proc.returncode:
        return []  # First adoption is checked against base OpenAPI in Gate 3.
    base = json.loads(proc.stdout)
    try:
        head = load_baseline(root)
    except ValueError as exc:
        return [f"[legacy-ratchet] {exc}"]
    errors = []
    if head.get("base_sha") != base.get("base_sha"):
        errors.append("[legacy-ratchet] historical base_sha cannot change")
    if not set(base.get("enforced_domains", [])) <= set(
        head.get("enforced_domains", [])
    ):
        errors.append("[legacy-ratchet] enforced_domains cannot shrink")
    if not baseline_routes(head) <= baseline_routes(base):
        errors.append("[legacy-ratchet] historical debt cannot grow")
    if head.get("scope_exclusions", []) != base.get("scope_exclusions", []):
        errors.append(
            "[legacy-ratchet] scope_exclusions changed without contract-change approval"
        )
    return errors


def check_legacy_coverage(
    root: Path, base: set[Route], head: set[Route], covered: set[Route]
) -> list[str]:
    try:
        data = load_baseline(root)
    except ValueError as exc:
        return [f"[legacy-ratchet] {exc}"]
    if not data:
        if any(
            app == "backend" and route.split(" ", 1)[1].startswith("/api/")
            for app, route in base
        ):
            return [
                "[legacy-ratchet] legacy baseline is required for existing /api routes"
            ]
        return []
    errors = []
    debt = baseline_routes(data)
    exclusions: set[str] = set()
    for item in data.get("scope_exclusions", []):
        route = str(item.get("route", ""))
        if (
            not route
            or not item.get("reason")
            or not item.get("replacement_test")
            or "*" in route
        ):
            errors.append(
                "[legacy-ratchet] exclusions require exact route, reason, replacement_test"
            )
            continue
        normalized = normalize_route(route)
        if normalized not in ALLOWED_EXCLUSIONS:
            errors.append(
                f"[legacy-ratchet] business route cannot be scope-excluded: {route}"
            )
        if not (root / item["replacement_test"]).is_file():
            errors.append(f"[legacy-ratchet] replacement_test does not exist: {route}")
        if normalized in exclusions:
            errors.append(f"[legacy-ratchet] duplicate scope exclusion: {route}")
        exclusions.add(normalized)
        if ("backend", normalized) not in base:
            errors.append(f"[legacy-ratchet] exclusion is not a base route: {route}")
    for route in debt:
        if ("backend", route) not in base:
            errors.append(f"[legacy-ratchet] debt is not a base route: {route}")
        if not route.split(" ", 1)[1].startswith("/api/"):
            errors.append(f"[legacy-ratchet] debt is outside /api: {route}")
    enforced = set(data.get("enforced_domains", []))
    for app, route in sorted(head):
        if app != "backend" or not route.split(" ", 1)[1].startswith("/api/"):
            continue
        if route in exclusions:
            continue
        if legacy_domain(route.split(" ", 1)[1]) in enforced:
            if (app, route) not in covered:
                errors.append(
                    f"[legacy-ratchet] enforced domain has uncovered route: {route}"
                )
            if route in debt:
                errors.append(
                    f"[legacy-ratchet] enforced domain cannot carry debt: {route}"
                )
        elif (app, route) in base and (app, route) not in covered and route not in debt:
            errors.append(f"[legacy-ratchet] unrecorded legacy debt: {route}")
    return errors
