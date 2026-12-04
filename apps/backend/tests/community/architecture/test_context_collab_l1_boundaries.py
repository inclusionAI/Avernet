"""Protect the context_collab L1 delivery boundary."""

from __future__ import annotations

import ast
from pathlib import Path

_L1 = Path(__file__).resolve().parents[3] / (
    "src/agentclaw/community/core/task/context_collab/l1_interoperate_deliver"
)
_FORBIDDEN = "agentclaw.community.core.task.task_runner.client"


def test_l1_delivery_does_not_depend_on_the_task_runner_client():
    violations: list[str] = []
    for path in sorted(_L1.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            imports: list[str] = []
            if isinstance(node, ast.Import):
                imports = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imports = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            if any(
                imported == _FORBIDDEN or imported.startswith(_FORBIDDEN + ".")
                for imported in imports
            ):
                violations.append(f"{path.relative_to(_L1)}:{node.lineno}")
    assert not violations, "L1 imports task-runner client:\n" + "\n".join(violations)
