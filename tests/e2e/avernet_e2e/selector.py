"""Select ready Simulator cases for a proposed or committed diff."""

from __future__ import annotations

import ast
import json
import re
import shlex
import subprocess
from pathlib import Path, PurePosixPath
from typing import TypedDict

from avernet_e2e.discovery import DiscoveredCase, scan_cases

SHARED_DIRS = {
    "simulator",
    "singlebox",
    "engine",
    "runtime",
    "middleware",
    "docker",
    "devops",
    "deploy",
    "deployment",
    "assembly",
    "submodules",
    "k8s",
    "kubernetes",
}
SHARED_APPS = {
    "baas",
    "gateway",
    "proxy",
    "bcs",
    "bcs-internal",
    "bcsfuse",
    "agentclawscs",
}
BOUNDARY_PARTS = {
    "auth",
    "authentication",
    "authorization",
    "authn",
    "authz",
    "baas",
    "boundary",
    "container",
    "di",
    "gateway",
    "identity",
    "middleware",
    "passport",
    "plugins",
    "protocol",
    "proxy",
    "runtime",
    "wiring",
}
BOUNDARY_FILES = {
    "app",
    "assembly",
    "bootstrap",
    "container",
    "dependencies",
    "main",
    "settings",
}
SIMULATOR_HELPERS = {"marker.py", "plugin.py", "sim_client.py"}
PYTHON_DIRECTIVE = re.compile(r"^(?:#!|# ///|#.*coding[:=]).*$", re.MULTILINE)


class Selection(TypedDict):
    simulator_required: bool
    decision_reason: str
    selected_cases: list[str]
    ready_service_api_cases: list[str]
    reason_by_case: dict[str, list[str]]
    pytest_args: list[str]
    service_api_policy: str


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True, stderr=subprocess.PIPE
    )


def _python_comment_only(root: Path, base: str, path: str) -> bool:
    try:
        revisions = [_git(root, "show", f"{ref}:{path}") for ref in (base, "HEAD")]
        if PYTHON_DIRECTIVE.findall(revisions[0]) != PYTHON_DIRECTIVE.findall(
            revisions[1]
        ):
            return False
        return ast.dump(ast.parse(revisions[0], type_comments=True)) == ast.dump(
            ast.parse(revisions[1], type_comments=True)
        )
    except (subprocess.CalledProcessError, SyntaxError, ValueError):
        return False


def _diff_paths(root: Path, base_ref: str) -> tuple[list[str], set[str]]:
    ref = _git(
        root, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}"
    ).strip()
    base = _git(root, "merge-base", ref, "HEAD").strip()
    # Raw diff exposes Git's file modes (including gitlinks) alongside the changed paths.
    records = _git(
        root,
        "diff",
        "--raw",
        "--no-renames",
        "--ignore-submodules=none",
        "-z",
        f"{base}...HEAD",
        "--",
    ).split("\0")
    changed: list[str] = []
    gitlinks: set[str] = set()
    for header, path in zip(records[::2], records[1::2]):
        before, after, *_ = header[1:].split()
        if "160000" in (before, after):
            gitlinks.add(path)
        if (
            before == after
            and before in {"100644", "100755"}
            and path.endswith(".py")
            and _python_comment_only(root, base, path)
        ):
            continue
        changed.append(path)
    return changed, gitlinks


def _relative_path(root: Path, path: str) -> PurePosixPath:
    path = Path(path)
    if path.is_absolute():
        path = path.relative_to(root)
    if ".." in path.parts or not path.parts:
        raise ValueError(f"Expected a repository-relative file path, got {path}")
    return PurePosixPath(path.as_posix())


def _is_non_runtime(path: PurePosixPath) -> bool:
    parts = path.parts
    if path.suffix.lower() in {".md", ".rst", ".adoc"} or {"docs", "specs"} & set(
        parts[:-1]
    ):
        return True
    if parts[0] == ".github" or path.name in {".gitignore", ".editorconfig", "LICENSE"}:
        return True
    for index, part in enumerate(parts[:-1]):
        if part in {"test", "tests", "__tests__"}:
            return not {"e2e", "simulator", "acceptance", "integration"} & set(
                parts[index + 1 : -1]
            )
    return path.name.startswith("test_") or path.stem.endswith(
        (".test", ".spec", "_test")
    )


def _shared_boundary(path: PurePosixPath, app: str | None) -> bool:
    parts = set(path.parts[:-1])
    stem = path.stem.lower()
    return (
        app in SHARED_APPS
        or bool(SHARED_DIRS & parts)
        or path.name
        in {
            ".gitmodules",
            "ocb-public",
            "Dockerfile",
            "dist-workspace.toml",
            "justfile",
        }
        or path.name.startswith(("Dockerfile.", "docker-compose", "compose."))
        or bool(BOUNDARY_PARTS & (parts | set(stem.replace("-", "_").split("_"))))
        or (app is not None and stem in BOUNDARY_FILES)
        or (app is None and path.parts[0] in {"packages", "src", "infra", "config"})
    )


def _domain(value: str) -> str:
    return value.lower().replace("_", "-")


def _domain_cases(
    path: PurePosixPath, cases: list[DiscoveredCase]
) -> tuple[str, list[DiscoveredCase]]:
    # Source names often use underscores where suites and HTTP routes use hyphens.
    by_domain: dict[str, list[DiscoveredCase]] = {}
    for case in cases:
        domains = {_domain(PurePosixPath(case.rel_file).stem.removeprefix("test_"))}
        domains.add(_domain(case.suite).removeprefix(f"{case.app}-"))
        for cover in case.covers:
            domains.update(
                _domain(part)
                for part in cover.partition(" ")[2].split("/")
                if part
                and not part.startswith("{")
                and part not in {"api", "openapi", "v1", "v2"}
            )
        for domain in domains:
            by_domain.setdefault(domain, []).append(case)
    for part in (path.stem, *reversed(path.parts[2:-1])):
        domain = _domain(part)
        if domain in by_domain:
            return domain, by_domain[domain]
    return "", cases


def select_cases(
    root: Path, *, base_ref: str, paths: list[str] | None = None
) -> Selection:
    discovered = scan_cases(root)
    indexed_files = {case.rel_file for case in discovered}
    ready = [
        case
        for case in discovered
        if case.layer == "simulator" and case.state == "ready"
    ]
    changed_paths, gitlinks = (
        _diff_paths(root, base_ref) if paths is None else (paths, set())
    )
    changed = sorted({_relative_path(root, path) for path in changed_paths})
    reasons: dict[str, list[str]] = {}
    pytest_args: set[str] = set()
    triggers: list[str] = []
    for path in changed:
        rel_file = path.as_posix()
        if rel_file not in gitlinks and _is_non_runtime(path):
            continue
        parts = path.parts
        app = parts[1] if len(parts) > 2 and parts[0] == "apps" else None
        in_app = [case for case in ready if case.app == app]
        direct = [case for case in in_app if case.rel_file == rel_file]
        if rel_file in gitlinks:
            reason, matched = "Changed Git submodule revision", ready
        elif direct:
            reason, matched = "Changed Simulator case file", direct
        elif rel_file in indexed_files:
            continue
        elif _shared_boundary(path, app) or (
            path.parent.as_posix() == "tests/e2e/avernet_e2e"
            and path.name in SIMULATOR_HELPERS
        ):
            reason, matched = (
                "Shared runtime, service boundary, or Simulator fixture",
                ready,
            )
        elif in_app:
            domain, matched = _domain_cases(path, in_app)
            reason = (
                f"Route or suite domain {domain}" if domain else f"Affected app {app}"
            )
        else:
            continue

        trigger = f"{reason} ({rel_file})"
        triggers.append(trigger)
        for case in matched:
            reasons.setdefault(case.id, []).append(trigger)
            pytest_args.add(case.pytest_arg)

    if triggers and not reasons:
        triggers.append(
            "No ready Simulator cases match; mandatory coverage is unavailable"
        )
    return {
        "simulator_required": bool(triggers),
        "decision_reason": "; ".join(triggers)
        or "No changed runtime paths match a Simulator trigger",
        "selected_cases": sorted(reasons),
        "ready_service_api_cases": sorted(
            {
                case.id
                for case in discovered
                if case.layer == "service-api" and case.state == "ready"
            }
        ),
        "reason_by_case": dict(sorted(reasons.items())),
        "pytest_args": sorted(pytest_args),
        "service_api_policy": "full",
    }


def format_selection(selection: Selection, output_format: str) -> str:
    if output_format == "pytest":
        # One shell-quoted argument per line; use JSON when passing an argv array.
        return "".join(f"{shlex.quote(arg)}\n" for arg in selection["pytest_args"])
    if output_format == "md":
        required = "required" if selection["simulator_required"] else "not required"
        lines = [
            f"- **Simulator**: {required} ({selection['decision_reason']})",
            "- **service-api**: full suite required",
        ]
        lines.extend(
            f"- `{case_id}` — {'; '.join(reasons)}"
            for case_id, reasons in selection["reason_by_case"].items()
        )
        return "\n".join(lines) + "\n"
    return json.dumps(selection, indent=2, ensure_ascii=False) + "\n"
