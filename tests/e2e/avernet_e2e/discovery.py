"""Static discovery of Code-First E2E metadata without importing tests."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from avernet_e2e.gates import (
    _ast_const_str,
    _ast_const_str_list,
    _is_e2e_case_decorator,
)


@dataclass(frozen=True)
class DiscoveredCase:
    """AST-extracted metadata for one @e2e_case function."""

    app: str
    id: str
    layer: str
    suite: str
    covers: tuple[str, ...]
    state: str
    summary: str
    rel_file: str
    func_name: str
    class_names: tuple[str, ...] = ()

    @property
    def pytest_arg(self) -> str:
        return "::".join((self.rel_file, *self.class_names, self.func_name))


def scan_cases(repo_root: Path) -> list[DiscoveredCase]:
    """Scan apps/*/tests/e2e/**/test_*.py for @e2e_case definitions using AST."""
    discovered: list[DiscoveredCase] = []
    apps_dir = repo_root / "apps"
    if not apps_dir.is_dir():
        return discovered

    for app_dir in sorted(apps_dir.iterdir()):
        e2e_dir = app_dir / "tests" / "e2e"
        if not e2e_dir.is_dir():
            continue
        for py_file in sorted(e2e_dir.rglob("test_*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            rel_file = py_file.relative_to(repo_root).as_posix()
            for node, class_names in _test_functions(tree.body):
                for dec in node.decorator_list:
                    if not _is_e2e_case_decorator(dec):
                        continue
                    assert isinstance(dec, ast.Call)
                    kw = {k.arg: k.value for k in dec.keywords if k.arg}
                    case_id = _ast_const_str(kw.get("id"))
                    if not case_id:
                        continue
                    discovered.append(
                        DiscoveredCase(
                            app=app_dir.name,
                            id=case_id,
                            layer=_ast_const_str(kw.get("layer"), "service-api"),
                            suite=_ast_const_str(kw.get("suite")),
                            covers=_ast_const_str_list(kw.get("covers")),
                            state=_ast_const_str(kw.get("state"), "draft"),
                            summary=_ast_const_str(kw.get("summary")),
                            rel_file=rel_file,
                            func_name=node.name,
                            class_names=class_names,
                        )
                    )
    return sorted(discovered, key=lambda c: (c.app, c.suite, c.id))


def _test_functions(
    nodes: list[ast.stmt], class_names: tuple[str, ...] = ()
) -> Iterator[tuple[ast.FunctionDef | ast.AsyncFunctionDef, tuple[str, ...]]]:
    for node in nodes:
        if isinstance(node, ast.ClassDef):
            yield from _test_functions(node.body, (*class_names, node.name))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node, class_names
