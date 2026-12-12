"""Freeze oversized files and functions while allowing incremental reductions."""

import ast
from pathlib import Path

from ._baseline import assert_frozen

SECBAAS = Path(__file__).resolve().parents[2] / "src" / "secbaas" / "community"
_HIGH_THRESHOLD_KINDS = {"_protocols.py", "_models.py", "__init__.py"}


def _oversized_files() -> dict[str, int]:
    findings = {}
    for path in SECBAAS.rglob("*.py"):
        threshold = 1000 if path.name in _HIGH_THRESHOLD_KINDS else 500
        size = len(path.read_text().splitlines())
        if size > threshold:
            findings[path.relative_to(SECBAAS).as_posix()] = size
    return findings


class _FunctionSizes(ast.NodeVisitor):
    def __init__(self):
        self.scope: list[str] = []
        self.sizes: dict[str, int] = {}
        self.occurrences: dict[str, int] = {}

    def visit_ClassDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node):
        name = ".".join([*self.scope, node.name])
        occurrence = self.occurrences.get(name, 0) + 1
        self.occurrences[name] = occurrence
        if occurrence > 1:
            name = f"{name}#{occurrence}"
        size = node.body[-1].end_lineno - node.body[0].lineno + 1
        if size > 50:
            self.sizes[name] = size
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef


def _oversized_functions() -> dict[str, int]:
    findings = {}
    for path in SECBAAS.rglob("*.py"):
        visitor = _FunctionSizes()
        visitor.visit(ast.parse(path.read_text()))
        relative = path.relative_to(SECBAAS).as_posix()
        findings.update(
            {f"{relative}::{name}": size for name, size in visitor.sizes.items()}
        )
    return findings


def test_source_files_not_oversized():
    assert_frozen("oversized_files", _oversized_files(), allow_shrink=True)


def test_no_fat_functions():
    assert_frozen("oversized_functions", _oversized_functions(), allow_shrink=True)
