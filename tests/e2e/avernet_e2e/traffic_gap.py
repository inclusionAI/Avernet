"""Analyze sanitized gateway traffic against public OpenAPI and the E2E inventory.

Run with `PYTHONPATH=tests/e2e python -m avernet_e2e.traffic_gap --help`.
The JSONL input uses epoch-second buckets and canonical OpenAPI templates.
Use trusted, locally exported specifications when normalizing request targets.
For BaaS, use `--app baas --prefix /api/v1/ --prefix /openapi/v1/ --prefix /bcn/`.
"""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter, defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from avernet_e2e.cli import DiscoveredCase, scan_cases

OPENAPI_PREFIX = "/openapi/v1/"
OUTSIDE_OPENAPI = "<outside-openapi>"
UNMATCHED_OPENAPI = "<unmatched-openapi>"
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}
PARAMETER = re.compile(r"\{[^{}]+\}")
MAX_STEPS = 5

Route = tuple[str, str]


class RouteMatcher:
    """Match by HTTP method, then by static segments from left to right."""

    def __init__(
        self,
        spec: dict,
        *,
        prefix: str = OPENAPI_PREFIX,
        prefixes: tuple[str, ...] | None = None,
    ) -> None:
        self.prefixes = (prefix,) if prefixes is None else prefixes
        self.routes: dict[Route, set[str]] = {}
        self._patterns: dict[str, list[tuple[str, re.Pattern[str]]]] = defaultdict(list)
        paths = spec["paths"]
        ordered = sorted(
            (path for path in paths if path.startswith(self.prefixes)),
            key=lambda path: (
                tuple(bool(PARAMETER.search(segment)) for segment in path.split("/")),
                path,
            ),
        )
        for path in ordered:
            pieces = re.split(r"(\{[^{}]+\})", path)
            pattern = re.compile(
                "".join(
                    "[^/]+" if PARAMETER.fullmatch(piece) else re.escape(piece)
                    for piece in pieces
                )
            )
            item = paths[path]
            for name, operation in item.items():
                method = name.upper()
                if method not in METHODS:
                    continue
                self.routes[method, path] = {
                    parameter["name"]
                    for parameter in (
                        *item.get("parameters", ()),
                        *operation.get("parameters", ()),
                    )
                    if parameter.get("in") == "query"
                }
                self._patterns[method].append((path, pattern))

    def unmatched_bucket(self, path: str) -> str:
        return UNMATCHED_OPENAPI if path.startswith(self.prefixes) else OUTSIDE_OPENAPI

    def normalize(self, method: str, target: str) -> tuple[str, list[str]]:
        """Return only a spec template and allowlisted query keys, or a safe bucket."""
        parsed = urlsplit(target)
        path = unquote(parsed.path)
        if (method, path) in self.routes:
            template = path
        else:
            template = next(
                (
                    name
                    for name, pattern in self._patterns.get(method, ())
                    if pattern.fullmatch(path)
                ),
                self.unmatched_bucket(path),
            )
        known_keys = self.routes.get((method, template), set())
        keys = {
            key
            for key, _ in parse_qsl(parsed.query, keep_blank_values=True)
            if key in known_keys
        }
        return template, sorted(keys)


@dataclass(frozen=True)
class Observation:
    timestamp_bucket: int
    method: str
    normalized_path: str
    query_param_keys: list[str]
    status_code: int
    latency_ms: float
    hashed_client_key: str

    @property
    def route(self) -> Route:
        return self.method, self.normalized_path


def request_stats(rows: list[Observation]) -> dict:
    statuses = Counter(row.status_code for row in rows)
    latencies = sorted(row.latency_ms for row in rows)
    errors_4xx = sum(count for code, count in statuses.items() if 400 <= code < 500)
    errors_5xx = sum(count for code, count in statuses.items() if 500 <= code < 600)
    return {
        "requests": len(rows),
        "p95_ms": latencies[math.ceil(len(rows) * 0.95) - 1],
        "errors_4xx": errors_4xx,
        "errors_5xx": errors_5xx,
        "error_rate": (errors_4xx + errors_5xx) / len(rows),
        "statuses": dict(sorted(statuses.items())),
    }


def count_paths(
    rows: Iterable[Observation], backend: RouteMatcher, idle_seconds: int
) -> Counter:
    """Count each contiguous 2–5-step sequence once per inferred client session."""
    by_client = defaultdict(list)
    for row in rows:
        by_client[row.hashed_client_key].append(row)
    paths: Counter = Counter()
    for observations in by_client.values():
        steps: deque[Route] = deque(maxlen=MAX_STEPS)
        seen: set[tuple[Route, ...]] = set()
        previous_time = None
        ordered = sorted(observations, key=lambda row: row.timestamp_bucket)
        for timestamp, bucket in groupby(ordered, key=lambda row: row.timestamp_bucket):
            if previous_time is not None and timestamp - previous_time > idle_seconds:
                steps.clear()
                seen.clear()
            previous_time = timestamp
            routes = {row.route for row in bucket}
            if len(routes) != 1 or not routes.issubset(backend.routes):
                # Distinct requests in the same second have no observable order.
                steps.clear()
                continue
            (route,) = routes
            if steps and route == steps[-1]:
                continue
            steps.append(route)
            for size in range(2, len(steps) + 1):
                seen_path = tuple(steps)[-size:]
                if seen_path not in seen:
                    paths[seen_path] += 1
                    seen.add(seen_path)
    return paths


def analyze(
    rows: Iterable[Observation],
    backend: RouteMatcher,
    cases: list[DiscoveredCase],
    verified: set[str],
    gateway: RouteMatcher | None = None,
    *,
    idle_seconds: int = 300,
    top_paths: int = 15,
    app: str = "backend",
) -> dict:
    active_cases = [
        case for case in cases if case.app == app and case.state != "retired"
    ]
    route_cases = defaultdict(list)
    for case in active_cases:
        for route in case.covers:
            route_cases[route].append(case.id)

    groups = defaultdict(list)
    gateway_groups = defaultdict(list)
    accepted = []
    for row in rows:
        if row.method not in METHODS:
            continue
        if row.route in backend.routes:
            groups[row.route].append(row)
        elif gateway and row.route in gateway.routes:
            gateway_groups[row.route].append(row)
        else:
            if row.normalized_path not in {UNMATCHED_OPENAPI, OUTSIDE_OPENAPI}:
                bucket = backend.unmatched_bucket(row.normalized_path)
                row = replace(row, normalized_path=bucket, query_param_keys=[])
            gateway_groups[row.route].append(row)
        accepted.append(row)

    routes = []
    for route, observations in sorted(groups.items()):
        label = " ".join(route)
        case_ids = sorted(route_cases[label])
        confirmed = sorted(set(case_ids) & verified)
        coverage = (
            "verified" if confirmed else "unverified" if case_ids else "uncovered"
        )
        routes.append(
            {
                "route": label,
                **request_stats(observations),
                "coverage": coverage,
                "cases": case_ids,
                "verified_cases": confirmed,
            }
        )
    paths = []
    counts = count_paths(accepted, backend, idle_seconds)
    for path, count in sorted(
        counts.items(), key=lambda item: (-item[1], -len(item[0]), item[0])
    )[:top_paths]:
        labels = [" ".join(route) for route in path]
        candidates = set.intersection(*(set(route_cases[label]) for label in labels))
        paths.append(
            {
                "steps": labels,
                "sessions": count,
                "candidate_cases": sorted(candidates),
                "verified_candidates": sorted(candidates & verified),
            }
        )

    matched_requests = sum(route["requests"] for route in routes)
    return {
        "parsed_requests": len(accepted),
        f"{app}_requests": matched_requests,
        f"covered_{app}_requests": sum(
            route["requests"] for route in routes if route["cases"]
        ),
        f"verified_{app}_requests": sum(
            route["requests"] for route in routes if route["verified_cases"]
        ),
        f"{app}_routes": sorted(
            routes, key=lambda route: (-route["requests"], route["route"])
        ),
        "gateway_routes": [
            {"route": " ".join(route), **request_stats(observations)}
            for route, observations in sorted(
                gateway_groups.items(), key=lambda item: (-len(item[1]), item[0])
            )
        ],
        "golden_paths": paths,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openapi", required=True, type=Path)
    parser.add_argument("--gateway-openapi", type=Path)
    parser.add_argument("--app", choices=("backend", "baas"), default="backend")
    parser.add_argument(
        "--prefix", action="append", help="Spec path prefix. Repeat for multiple prefixes."
    )
    parser.add_argument(
        "--observations", required=True, type=Path, help="Sanitized JSONL observations"
    )
    parser.add_argument(
        "--valid-cases",
        required=True,
        type=Path,
        help="Verification evidence JSON with a valid list",
    )
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--idle-seconds", type=int, default=300)
    parser.add_argument("--top-paths", type=int, default=15)
    args = parser.parse_args()
    if args.idle_seconds <= 0 or args.top_paths <= 0:
        parser.error("--idle-seconds and --top-paths require positive values")
    prefixes = tuple(args.prefix) if args.prefix else None
    backend = RouteMatcher(json.loads(args.openapi.read_text()), prefixes=prefixes)
    gateway = (
        RouteMatcher(json.loads(args.gateway_openapi.read_text()))
        if args.gateway_openapi
        else None
    )
    verified = {
        entry["id"] for entry in json.loads(args.valid_cases.read_text())["valid"]
    }
    with args.observations.open() as source:
        rows = (Observation(**json.loads(line)) for line in source if line.strip())
        report = analyze(
            rows,
            backend,
            scan_cases(args.repo_root),
            verified,
            gateway,
            idle_seconds=args.idle_seconds,
            top_paths=args.top_paths,
            app=args.app,
        )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
