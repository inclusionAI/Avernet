"""Static quality, base-branch ground truth, and OpenAPI coverage hard gates."""

from __future__ import annotations

import ast
import json
import re
import subprocess
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from avernet_e2e.legacy_baseline import check_baseline_change, check_legacy_coverage
from avernet_e2e.route_scope import in_scope, normalize_route, qualified_routes

VALID_LAYERS = frozenset({"service-api", "simulator"})
VALID_STATES = frozenset({"draft", "ready", "retired"})
HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})
COVER_PATTERN = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|WS)\s+(/\S+)$")
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH"})
SQL_INSERT_PATTERN = re.compile(r"\bINSERT\s+INTO\b", re.IGNORECASE)

FORBIDDEN_IDENTIFIERS = frozenset({
    "monkeypatch",
    "MagicMock",
    "AsyncMock",
    "DatabasePlugin",
})
FORBIDDEN_MOCK_MODULE = "unittest.mock"
FORBIDDEN_SQL_ENDPOINT = "/local/sql/execute"
CLEANUP_FIXTURE_NAMES = frozenset({"sim_api", "resource_registry", "registry"})


@dataclass(frozen=True)
class CaseLintSnapshot:
    """AST-extracted metadata and quality metrics for one @e2e_case function."""

    app: str
    id: str
    layer: str
    suite: str
    covers: tuple[str, ...]
    state: str
    summary: str
    rel_file: str
    func_name: str
    assertion_count: int
    non_status_assertion_count: int
    has_semantic_wait: bool
    has_skip_marker: bool
    has_cleanup_hook: bool
    is_pytest_discoverable: bool = True


def load_openapi_routes(spec_path: Path, prefix: str = "/openapi/v1") -> set[str]:
    """Load normalized HTTP routes matching prefix from a dumped OpenAPI JSON."""
    data = json.loads(spec_path.read_text(encoding="utf-8"))
    paths = data.get("paths") or {}
    routes: set[str] = set()
    for path, methods in paths.items():
        if not isinstance(path, str) or not (not prefix or path == prefix or path.startswith(prefix + "/")) or not isinstance(methods, dict):
            continue
        for method in methods:
            if isinstance(method, str) and method.lower() in HTTP_METHODS:
                routes.add(normalize_route(f"{method.upper()} {path}"))
    return routes


def _ast_const_str(node: ast.AST | None, default: str = "") -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip()
    return default


def _ast_const_str_list(node: ast.AST | None) -> tuple[str, ...]:
    if isinstance(node, (ast.List, ast.Tuple)):
        items = [_ast_const_str(el) for el in node.elts]
        return tuple(x for x in items if x)
    return ()


def _is_e2e_case_decorator(dec: ast.AST) -> bool:
    if not isinstance(dec, ast.Call):
        return False
    func = dec.func
    return (isinstance(func, ast.Name) and func.id == "e2e_case") or (
        isinstance(func, ast.Attribute) and func.attr == "e2e_case"
    )


def _attr_dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _attr_dotted_name(node.value)
        return f"{parent}.{node.attr}" if parent else node.attr
    return ""


def _is_status_expr(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in {"status", "status_code"} or node.id.endswith("_status")
    if isinstance(node, ast.Attribute):
        return node.attr in {"status", "status_code"}
    return False


def _is_http_status_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) and isinstance(node.value, int) and not isinstance(node.value, bool):
        return 100 <= node.value <= 599
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return bool(node.elts) and all(_is_http_status_literal(el) for el in node.elts)
    return False


def _is_status_only_assert(node: ast.Assert) -> bool:
    test = node.test
    if isinstance(test, ast.Compare) and len(test.comparators) >= 1:
        parts = [test.left, *test.comparators]
        has_status = any(_is_status_expr(p) for p in parts)
        others_are_status_literals = all(_is_status_expr(p) or _is_http_status_literal(p) for p in parts)
        return has_status and others_are_status_literals
    return False


def _is_expect_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "expect"
    )


def _is_status_only_expect(call: ast.Call) -> bool:
    name_arg = _ast_const_str(call.args[0]) if call.args else ""
    if not name_arg:
        for kw in call.keywords:
            if kw.arg == "name":
                name_arg = _ast_const_str(kw.value)
                break
    actual_arg = call.args[1] if len(call.args) >= 2 else None
    expected_arg = call.args[2] if len(call.args) >= 3 else None
    for kw in call.keywords:
        if kw.arg == "actual":
            actual_arg = kw.value
        elif kw.arg == "expected":
            expected_arg = kw.value

    if "status" in name_arg.lower():
        if expected_arg is not None and _is_http_status_literal(expected_arg):
            return True
        if actual_arg is not None and _is_status_expr(actual_arg):
            return True
    if actual_arg is not None and _is_status_expr(actual_arg) and expected_arg is not None and _is_http_status_literal(expected_arg):
        return True
    return False


def _is_skip_expr(expr: ast.AST) -> bool:
    if isinstance(expr, (ast.List, ast.Tuple, ast.Set)):
        return any(_is_skip_expr(el) for el in expr.elts)
    target = expr.func if isinstance(expr, ast.Call) else expr
    dotted = _attr_dotted_name(target)
    return dotted.endswith(".skip") or dotted.endswith(".skipif") or dotted in {"skip", "skipif"}


def _body_has_skip_pytestmark(stmts: list[ast.stmt]) -> bool:
    for stmt in stmts:
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
            value = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets = [stmt.target]
            value = stmt.value
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in targets) and _is_skip_expr(value):
            return True
    return False


def _has_skip_marker(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if any(_is_skip_expr(dec) for dec in fn.decorator_list):
        return True
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            dotted = _attr_dotted_name(node.func)
            if dotted == "pytest.skip":
                return True
    return False


def _has_cleanup_hook(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    param_names = {a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs}
    if param_names & CLEANUP_FIXTURE_NAMES:
        return True
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in {"register", "delete", "cleanup", "cleanup_all"} or attr.startswith(("delete_", "cleanup_")):
                return True
        elif isinstance(node.func, ast.Name):
            name = node.func.id
            if name in {"cleanup", "register"} or name.startswith(("delete_", "cleanup_")):
                return True
    return False


def _is_pytest_discoverable_class(cls: ast.ClassDef) -> bool:
    if not cls.name.startswith("Test"):
        return False
    return not any(
        isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == "__init__"
        for stmt in cls.body
    )


def _extract_case_snapshots_from_source(
    source: str,
    rel_file: str,
    app: str,
) -> list[CaseLintSnapshot]:
    tree = ast.parse(source, filename=rel_file)
    snapshots: list[CaseLintSnapshot] = []

    def _visit_block(stmts: list[ast.stmt], inherited_skip: bool, enclosing_discoverable: bool) -> None:
        block_skip = inherited_skip or _body_has_skip_pytestmark(stmts)
        for node in stmts:
            if isinstance(node, ast.ClassDef):
                class_skip = block_skip or any(_is_skip_expr(dec) for dec in node.decorator_list)
                class_discoverable = enclosing_discoverable and _is_pytest_discoverable_class(node)
                _visit_block(node.body, class_skip, class_discoverable)
                continue
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not _is_e2e_case_decorator(dec):
                    continue
                assert isinstance(dec, ast.Call)
                kw = {k.arg: k.value for k in dec.keywords if k.arg}
                case_id = _ast_const_str(kw.get("id"))
                layer = _ast_const_str(kw.get("layer"), "service-api")
                suite = _ast_const_str(kw.get("suite"))
                covers = _ast_const_str_list(kw.get("covers"))
                state = _ast_const_str(kw.get("state"), "draft")
                summary = _ast_const_str(kw.get("summary"))

                total_assertions = 0
                non_status_assertions = 0
                has_semantic_wait = False

                for child in ast.walk(node):
                    if isinstance(child, ast.Assert):
                        total_assertions += 1
                        if not _is_status_only_assert(child):
                            non_status_assertions += 1
                    elif _is_expect_call(child):
                        assert isinstance(child, ast.Call)
                        total_assertions += 1
                        if not _is_status_only_expect(child):
                            non_status_assertions += 1
                    elif isinstance(child, ast.Call):
                        dotted = _attr_dotted_name(child.func)
                        leaf = dotted.rsplit(".", 1)[-1]
                        if leaf.startswith("wait_"):
                            has_semantic_wait = True

                snapshots.append(
                    CaseLintSnapshot(
                        app=app,
                        id=case_id,
                        layer=layer,
                        suite=suite,
                        covers=covers,
                        state=state,
                        summary=summary,
                        rel_file=rel_file,
                        func_name=node.name,
                        assertion_count=total_assertions,
                        non_status_assertion_count=non_status_assertions,
                        has_semantic_wait=has_semantic_wait,
                        has_skip_marker=block_skip or _has_skip_marker(node),
                        has_cleanup_hook=_has_cleanup_hook(node),
                        is_pytest_discoverable=enclosing_discoverable and node.name.startswith("test_"),
                    )
                )

    _visit_block(tree.body, False, True)
    return snapshots


def _check_blackbox_violations(source: str, rel_file: str) -> list[str]:
    errors: list[str] = []
    tree = ast.parse(source, filename=rel_file)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == FORBIDDEN_MOCK_MODULE or alias.name.startswith(f"{FORBIDDEN_MOCK_MODULE}."):
                    errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden import '{alias.name}'")
                if alias.name.rsplit(".", 1)[-1] in FORBIDDEN_IDENTIFIERS:
                    errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden import '{alias.name}'")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == FORBIDDEN_MOCK_MODULE or mod.startswith(f"{FORBIDDEN_MOCK_MODULE}."):
                errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden import from '{mod}'")
            for alias in node.names:
                if alias.name in FORBIDDEN_IDENTIFIERS:
                    errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden import '{alias.name}'")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_IDENTIFIERS:
            errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden reference '{node.id}'")
        elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_IDENTIFIERS:
            errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden attribute '{node.attr}'")
        elif isinstance(node, ast.arg) and node.arg in FORBIDDEN_IDENTIFIERS:
            errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden fixture '{node.arg}'")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if SQL_INSERT_PATTERN.search(val):
                errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden raw SQL string literal ('INSERT INTO')")
            if FORBIDDEN_SQL_ENDPOINT in val:
                errors.append(f"[black-box] {rel_file}:{node.lineno} forbidden local SQL endpoint '{FORBIDDEN_SQL_ENDPOINT}'")
    return errors


def _iter_app_e2e_python_files(repo_root: Path) -> Iterable[tuple[str, Path]]:
    apps_dir = repo_root / "apps"
    if not apps_dir.is_dir():
        return
    for app_dir in sorted(apps_dir.iterdir()):
        e2e_dir = app_dir / "tests" / "e2e"
        if not e2e_dir.is_dir():
            continue
        for py_file in sorted(e2e_dir.rglob("*.py")):
            yield app_dir.name, py_file


def lint_e2e_cases(
    repo_root: Path, openapi_spec: Path | Iterable[Path] | None = None
) -> list[str]:
    """Run Gate 1 static quality & anti-fluff checks over Code-First @e2e_case suites."""
    errors: list[str] = []
    specs = (openapi_spec,) if isinstance(openapi_spec, Path) else tuple(openapi_spec or ())
    known_openapi_routes = qualified_routes(specs)
    seen_ids: dict[str, str] = {}

    apps_dir = repo_root / "apps"
    if not apps_dir.is_dir():
        return errors

    for app_dir in sorted(apps_dir.iterdir()):
        e2e_dir = app_dir / "tests" / "e2e"
        if not e2e_dir.is_dir():
            continue

        all_py_files = sorted(e2e_dir.rglob("*.py"))
        code_first_dirs: set[Path] = set()
        code_first_test_files: dict[Path, list[CaseLintSnapshot]] = {}
        has_legacy_unmarked_tests = False

        for py_file in all_py_files:
            if not py_file.name.startswith("test_"):
                continue
            rel_file = py_file.relative_to(repo_root).as_posix()
            source = py_file.read_text(encoding="utf-8")
            snapshots = _extract_case_snapshots_from_source(source, rel_file, app_dir.name)
            if snapshots:
                code_first_test_files[py_file] = snapshots
                code_first_dirs.add(py_file.parent)
            else:
                has_legacy_unmarked_tests = True

        # Skip pre-existing non-Code-First suites (e.g. legacy ASGI/FUSE tests) until they adopt @e2e_case.
        if not code_first_test_files:
            continue

        for py_file in all_py_files:
            rel_file = py_file.relative_to(repo_root).as_posix()
            in_code_first_scope = (
                py_file in code_first_test_files
                or (
                    not py_file.name.startswith("test_")
                    and (not has_legacy_unmarked_tests or py_file.parent in code_first_dirs)
                )
            )
            if not in_code_first_scope:
                continue

            source = py_file.read_text(encoding="utf-8")
            errors.extend(_check_blackbox_violations(source, rel_file))

            for case in code_first_test_files.get(py_file, ()):
                loc = f"{case.rel_file}::{case.func_name}"
                if not case.id:
                    errors.append(f"[metadata] {loc} missing non-empty @e2e_case id")
                    continue

                if case.id in seen_ids:
                    errors.append(f"[metadata] duplicate @e2e_case id '{case.id}' in {loc} and {seen_ids[case.id]}")
                else:
                    seen_ids[case.id] = loc

                if not case.is_pytest_discoverable:
                    errors.append(
                        f"[discoverable] {case.id} ({loc}) is not discoverable by pytest "
                        "(function must start with 'test_' and any enclosing class must start with 'Test' without '__init__')"
                    )
                if case.layer not in VALID_LAYERS:
                    errors.append(f"[metadata] {case.id} ({loc}) invalid layer '{case.layer}'")
                if case.state not in VALID_STATES:
                    errors.append(f"[metadata] {case.id} ({loc}) invalid state '{case.state}'")

                if not case.covers:
                    errors.append(f"[metadata] {case.id} ({loc}) has empty covers list")
                else:
                    for cov in case.covers:
                        m = COVER_PATTERN.match(cov)
                        if not m:
                            errors.append(
                                f"[metadata] {case.id} ({loc}) malformed cover '{cov}' (expected 'METHOD /path')"
                            )
                            continue
                        path_part = m.group(2)
                        checks_schema = (case.app == "backend" and m.group(1) != "WS" and in_scope(path_part)) or (
                            case.app == "baas" and m.group(1) != "WS"
                        )
                        if specs and checks_schema:
                            norm = normalize_route(cov)
                            if (case.app, norm) not in known_openapi_routes:
                                errors.append(
                                    f"[openapi] {case.id} ({loc}) covers unknown OpenAPI route '{cov}' (normalized: '{norm}')"
                                )

                if case.assertion_count == 0:
                    errors.append(f"[assertion-depth] {case.id} ({loc}) has zero assertions")
                elif case.non_status_assertion_count == 0 and not case.has_semantic_wait:
                    errors.append(
                        f"[assertion-depth] {case.id} ({loc}) only asserts HTTP status code without business payload/state check"
                    )

                uses_mutating = any(
                    (m := COVER_PATTERN.match(cov)) and m.group(1) in MUTATING_METHODS
                    for cov in case.covers
                )
                if uses_mutating and not case.has_cleanup_hook:
                    errors.append(
                        f"[cleanup] {case.id} ({loc}) covers POST/PUT/PATCH without sim_api/registry or explicit delete/register cleanup"
                    )

    return errors


def _git_output(repo_root: Path, args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _collect_head_snapshots(repo_root: Path) -> dict[str, CaseLintSnapshot]:
    by_id: dict[str, CaseLintSnapshot] = {}
    for app_name, py_file in _iter_app_e2e_python_files(repo_root):
        if not py_file.name.startswith("test_"):
            continue
        rel_file = py_file.relative_to(repo_root).as_posix()
        source = py_file.read_text(encoding="utf-8")
        for snap in _extract_case_snapshots_from_source(source, rel_file, app_name):
            if snap.id:
                by_id[snap.id] = snap
    return by_id


def _collect_base_snapshots(repo_root: Path, base_ref: str) -> tuple[dict[str, CaseLintSnapshot], str | None]:
    rc, _, err = _git_output(repo_root, ["rev-parse", "--verify", f"{base_ref}^{{commit}}"])
    if rc != 0:
        return {}, f"[check-base] unable to resolve base ref '{base_ref}': {err.strip()}"

    rc, listing, err = _git_output(repo_root, ["ls-tree", "-r", "--name-only", base_ref, "--", "apps"])
    if rc != 0:
        return {}, f"[check-base] git ls-tree failed for '{base_ref}': {err.strip()}"

    by_id: dict[str, CaseLintSnapshot] = {}
    e2e_test_re = re.compile(r"^apps/([^/]+)/tests/e2e/(?:.+/)?test_[^/]+\.py$")
    for rel_path in listing.splitlines():
        m = e2e_test_re.match(rel_path.strip())
        if not m:
            continue
        app_name = m.group(1)
        rc, content, err = _git_output(repo_root, ["show", f"{base_ref}:{rel_path}"])
        if rc != 0:
            return {}, f"[check-base] git show {base_ref}:{rel_path} failed: {err.strip()}"
        for snap in _extract_case_snapshots_from_source(content, rel_path, app_name):
            if snap.id:
                by_id[snap.id] = snap
    return by_id, None


def check_base_ground_truth(
    repo_root: Path,
    base_ref: str = "origin/dev",
    allow_contract_change: bool = False,
) -> list[str]:
    """Run Gate 2 anti-tampering check comparing HEAD against base_ref ready cases."""
    baseline_errors = check_baseline_change(repo_root, base_ref)
    if allow_contract_change:
        return baseline_errors

    base_cases, git_error = _collect_base_snapshots(repo_root, base_ref)
    if git_error:
        return [git_error]

    head_cases = _collect_head_snapshots(repo_root)
    errors = baseline_errors

    for case_id, base in sorted(base_cases.items()):
        if base.state != "ready":
            continue
        head = head_cases.get(case_id)
        if head is None:
            errors.append(
                f"[base-truth] ready case '{case_id}' ({base.rel_file}::{base.func_name}) was deleted vs {base_ref}"
            )
            continue
        for field in ("app", "layer", "suite"):
            if getattr(head, field) != getattr(base, field):
                errors.append(f"[base-truth] ready case '{case_id}' changed {field} without contract-change approval")
        if head.state != "ready":
            errors.append(
                f"[base-truth] ready case '{case_id}' state changed from 'ready' to '{head.state}' without contract-change approval"
            )
        if head.has_skip_marker and not base.has_skip_marker:
            errors.append(
                f"[base-truth] ready case '{case_id}' added skip marker without contract-change approval"
            )
        if not head.is_pytest_discoverable and base.is_pytest_discoverable:
            errors.append(
                f"[base-truth] ready case '{case_id}' ({head.rel_file}::{head.func_name}) is no longer discoverable by pytest without contract-change approval"
            )
        base_covers_norm = {normalize_route(c): c for c in base.covers}
        head_covers_norm = {normalize_route(c) for c in head.covers}
        for norm_cov, raw_cov in base_covers_norm.items():
            if norm_cov not in head_covers_norm:
                errors.append(
                    f"[base-truth] ready case '{case_id}' removed covered route '{raw_cov}'"
                )
        if head.assertion_count < base.assertion_count:
            errors.append(
                f"[base-truth] ready case '{case_id}' weakened assertions ({head.assertion_count} < {base.assertion_count})"
            )

    return errors


def _load_union_openapi_routes(specs: Path | Sequence[Path]) -> set[tuple[str, str]]:
    spec_paths = [specs] if isinstance(specs, Path) else list(specs)
    return qualified_routes(spec_paths)


def check_openapi_coverage(
    repo_root: Path,
    base_openapi: Path | Sequence[Path],
    head_openapi: Path | Sequence[Path],
    exempt_file: Path,
    today: date | None = None,
) -> list[str]:
    """Run Gate 3 coverage check on new /openapi/v1/* and /api/* operations and legacy debt."""
    check_date = today or date.today()
    errors: list[str] = []

    base_routes = _load_union_openapi_routes(base_openapi)
    head_routes = _load_union_openapi_routes(head_openapi)
    added_routes = sorted(head_routes - base_routes)

    if not exempt_file.exists():
        return [f"[openapi-coverage] exemption file not found: {exempt_file}"]

    try:
        exempt_data = json.loads(exempt_file.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"[openapi-coverage] invalid JSON in {exempt_file}: {exc}"]

    raw_exemptions = exempt_data.get("exemptions")
    if not isinstance(raw_exemptions, list):
        return [f"[openapi-coverage] '{exempt_file}' must contain an 'exemptions' list"]

    valid_exempt_routes: set[tuple[str, str]] = set()
    for idx, entry in enumerate(raw_exemptions):
        if not isinstance(entry, dict):
            errors.append(f"[openapi-coverage] exemption #{idx} in {exempt_file} must be an object")
            continue
        route = str(entry.get("route", "")).strip()
        reason = str(entry.get("reason", "")).strip()
        expires_raw = str(entry.get("expires_at", "")).strip()
        if not route or not reason or not expires_raw:
            errors.append(
                f"[openapi-coverage] exemption #{idx} missing required fields (route, reason, expires_at)"
            )
            continue
        try:
            expires_at = date.fromisoformat(expires_raw)
        except ValueError:
            errors.append(
                f"[openapi-coverage] exemption for '{route}' has invalid expires_at '{expires_raw}' (expected YYYY-MM-DD)"
            )
            continue
        if expires_at < check_date:
            errors.append(
                f"[openapi-coverage] exemption for '{route}' expired on {expires_raw}"
            )
            continue
        norm_route = (str(entry.get("app", "backend")), normalize_route(route))
        if norm_route in valid_exempt_routes:
            errors.append(f"[openapi-coverage] duplicate exemption: {route}")
        if norm_route not in head_routes:
            errors.append(
                f"[openapi-coverage] stale exemption for '{route}' not found in head OpenAPI spec"
            )
            continue
        valid_exempt_routes.add(norm_route)

    head_cases = _collect_head_snapshots(repo_root)
    covered_routes: set[tuple[str, str]] = {
        (case.app, normalize_route(cov))
        for case in head_cases.values()
        if case.state in {"draft", "ready"} and case.is_pytest_discoverable
        and not case.has_skip_marker
        for cov in case.covers
    }

    errors.extend(check_legacy_coverage(repo_root, base_routes, head_routes, covered_routes))

    for route in added_routes:
        if route not in covered_routes and route not in valid_exempt_routes:
            errors.append(
                f"[openapi-coverage] newly added OpenAPI route '{route[1]}' (app={route[0]}) has no @e2e_case and no valid exemption"
            )

    return errors
