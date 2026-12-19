"""Freeze environment branching calls in core and contract layers (Rule 14)."""

import ast
from collections import Counter
from pathlib import Path

from ._baseline import assert_frozen

SECBAAS = Path(__file__).resolve().parents[2] / "src" / "secbaas" / "community"
_ENV_READERS = {"get_current_env", "is_dev", "is_prod", "get_local_ip"}


def _env_calls() -> Counter[str]:
    findings: Counter[str] = Counter()
    for layer in ("core", "api", "spi"):
        for path in (SECBAAS / layer).rglob("*.py"):
            tree = ast.parse(path.read_text())
            relative = path.relative_to(SECBAAS).as_posix()
            # Include the original spellings and aliases explicitly imported from env_utils.
            readers = set(_ENV_READERS)
            qualifiers = {"env_utils"}
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    if (node.module or "").split(".")[-1] == "env_utils":
                        readers.update(
                            alias.asname or alias.name
                            for alias in node.names
                            if alias.name in _ENV_READERS
                        )
                    qualifiers.update(
                        alias.asname or alias.name
                        for alias in node.names
                        if alias.name == "env_utils"
                    )
                elif isinstance(node, ast.Import):
                    qualifiers.update(
                        alias.asname or alias.name
                        for alias in node.names
                        if alias.name.split(".")[-1] == "env_utils"
                    )
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                function = node.func
                if isinstance(function, ast.Name) and function.id in readers:
                    findings[f"{relative}::{ast.unparse(node)}"] += 1
                elif (
                    isinstance(function, ast.Attribute)
                    and function.attr in _ENV_READERS
                ):
                    if ast.unparse(function.value) in qualifiers:
                        findings[f"{relative}::{ast.unparse(node)}"] += 1
    return findings


def test_env_branching_calls_do_not_grow():
    assert_frozen("env_calls", _env_calls())
