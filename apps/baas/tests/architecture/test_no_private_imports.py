"""Keep absolute imports on package public surfaces, including lazy imports."""

import ast
from collections import Counter
from pathlib import Path

from ._baseline import assert_frozen

SECBAAS = Path(__file__).resolve().parents[2] / "src" / "secbaas" / "community"


def _has_private_segment(module: str) -> bool:
    return module != "__future__" and any(
        part.startswith("_") for part in module.split(".")
    )


def _private_imports() -> Counter[str]:
    findings: Counter[str] = Counter()
    for path in SECBAAS.rglob("*.py"):
        relative = path.relative_to(SECBAAS).as_posix()
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _has_private_segment(alias.name):
                        findings[f"{relative}::import {alias.name}"] += 1
            elif isinstance(node, ast.ImportFrom) and not node.level:
                if node.module and _has_private_segment(node.module):
                    for alias in node.names:
                        findings[
                            f"{relative}::from {node.module} import {alias.name}"
                        ] += 1
    return findings


def test_no_full_path_private_imports():
    assert_frozen("private_imports", _private_imports())
