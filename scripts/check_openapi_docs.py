#!/usr/bin/env python3
"""Check hand-maintained OpenAPI tables in Backend docs against the dumped spec.

The router's OpenAPI description is the authoritative set of public operations.
A Markdown table that lists endpoints is prose restating that description, so it
drifts whenever an operation is renamed, removed, or moved to another method.
This gate compares every documented operation with the spec produced by
``apps/backend/scripts/dump_openapi.py`` and, for the surface a table claims to
own, also requires every spec operation to be documented.
"""

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (document, owning heading, base URL, owned path prefixes)
DOC_TABLES = (
    (
        "apps/backend/docs/openapi-v1/service-bot-openapi-contract.zh-CN.md",
        "## 接口清单",
        "/openapi/v1/bots",
        (
            "/openapi/v1/bots/all",
            "/openapi/v1/bots/{bot_id}/lifecycle",
            "/openapi/v1/bots/{bot_id}/edit-lock",
            "/openapi/v1/bots/{bot_id}/build-ignore",
        ),
    ),
)
ROW = re.compile(r"^\|\s*([A-Za-z]+)\s*\|\s*`([^`]+)`\s*\|")
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
HEADING = re.compile(r"^##\s", re.MULTILINE)


def section_rows(text, heading):
    """Return the table's (method, url) rows under ``heading``, or None."""
    marker = re.search(rf"^{re.escape(heading)}\s*$", text, re.MULTILINE)
    if marker is None:
        return None
    tail = text[marker.end():]
    following = HEADING.search(tail)
    if following is not None:
        tail = tail[: following.start()]
    rows = []
    fence = ""
    for line in tail.splitlines():
        marker = FENCE.match(line)
        if marker:
            token = marker[1]
            if not fence:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = ""
            continue
        if fence:
            continue
        match = ROW.match(line)
        if match is not None:
            rows.append((match.group(1).upper(), match.group(2)))
    return rows


def owned_surface(paths, prefixes):
    """Yield the (METHOD, path) operations under any owned prefix."""
    for path, operation in paths.items():
        if not any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes):
            continue
        for name in operation:
            if name.lower() in HTTP_METHODS:
                yield name.upper(), path


def check(spec, root):
    """Return (errors, documented_operation_count) for docs against spec."""
    paths = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths, dict) or not paths:
        return ["OpenAPI spec has no paths"], 0

    errors = []
    seen = set()
    operation_count = 0
    for relative, heading, base, owned in DOC_TABLES:
        document = root / relative
        if not document.is_file():
            errors.append(f"{relative}: document is missing")
            continue
        rows = section_rows(document.read_text(encoding="utf-8"), heading)
        if rows is None:
            errors.append(f"{relative}: missing section: {heading}")
            continue
        if not rows:
            errors.append(f"{relative}: no operations found under {heading}")
            continue

        documented = set()
        for method, url in rows:
            operation_count += 1
            if not url.startswith("/") or "://" in url:
                errors.append(f"{relative}: {method} {url} is not a relative path")
                continue
            path = base + url
            documented.add((method, path))
            key = (method, path)
            if key in seen:
                errors.append(f"{relative}: duplicate documented {method} {path}")
                continue
            seen.add(key)
            if method.lower() not in HTTP_METHODS:
                errors.append(f"{relative}: {method} {path} is not an HTTP method")
                continue
            operation = paths.get(path)
            if operation is None:
                errors.append(
                    f"{relative}: documented {method} {path} is absent from the spec"
                )
                continue
            methods = {
                name.lower()
                for name in operation
                if name.lower() in HTTP_METHODS
            }
            if method.lower() not in methods:
                errors.append(
                    f"{relative}: documented {method} {path} is not an operation "
                    f"(spec has: {', '.join(sorted(methods)) or 'none'})"
                )

        for prefix in owned:
            if not any(
                path == prefix or path.startswith(prefix + "/") for path in paths
            ):
                errors.append(
                    f"{relative}: owned prefix {prefix} matches no spec path"
                )

        for method, path in owned_surface(paths, owned):
            if (method, path) not in documented:
                errors.append(
                    f"{relative}: spec operation {method} {path} is not documented"
                )

    return errors, operation_count


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        spec = json.loads(args.spec.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"cannot read OpenAPI spec {args.spec}: {exc}", file=sys.stderr)
        return 2
    errors, operation_count = check(spec, ROOT)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Checked {operation_count} documented operations against {args.spec}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
