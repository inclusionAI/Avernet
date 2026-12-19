"""Keep infrastructure middleware imports behind SPI contracts."""

import ast
from collections import Counter
from pathlib import Path

from ._baseline import assert_frozen

SECBAAS = Path(__file__).resolve().parents[2] / "src" / "secbaas" / "community"

_FORBIDDEN_NAMES = {
    "sofapy",
    "sofapy_base",
    "mosn",
    "layotto",
    "zdas",
    "zcache",
    "arca",
    "poolab",
    "buservice",
}


def _infra_imports() -> Counter[str]:
    findings: Counter[str] = Counter()
    for layer in ("adapters", "api", "core", "spi"):
        for path in (SECBAAS / layer).rglob("*.py"):
            relative = path.relative_to(SECBAAS).as_posix()
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.split(".")[0] in _FORBIDDEN_NAMES:
                            findings[f"{relative}::import {alias.name}"] += 1
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    if (node.module or "").split(".")[0] in _FORBIDDEN_NAMES:
                        for alias in node.names:
                            findings[
                                f"{relative}::from {node.module} import {alias.name}"
                            ] += 1
    return findings


def test_no_new_infra_imports():
    assert_frozen("infra_imports", _infra_imports())
