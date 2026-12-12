"""The DSL candidate extension must not absorb product-specific Space policy."""

import ast
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[3] / "src" / "agentclaw" / "community"


def test_dsl_candidate_boundary_does_not_import_business_scope_or_repositories():
    files = [
        SOURCE / "core/task/context_collab/collaboration.py",
        SOURCE / "core/task/context_collab/g1_secure_govern/candidate_scope.py",
        *sorted(
            (
                SOURCE / "core/task/context_collab/l6_products/collaboration_runtime"
            ).glob("*.py")
        ),
    ]
    forbidden = (
        "agentclaw.community.core.spaces",
        "agentclaw.community.core.task.todos",
        "agentclaw.community.core.repository",
    )
    for path in files:
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), (path, node.module)
            elif isinstance(node, ast.Import):
                assert not any(
                    alias.name.startswith(forbidden) for alias in node.names
                ), path
            elif isinstance(node, (ast.Name, ast.arg)):
                assert getattr(node, "id", getattr(node, "arg", "")) != "space_id", path
            elif isinstance(node, ast.Constant):
                assert node.value != "space_id", path


def test_collaboration_contracts_stay_in_context_collab():
    assert (SOURCE / "core/task/context_collab/collaboration.py").is_file()
    assert not (SOURCE / "core/task/collaboration.py").exists()
    assert not (SOURCE / "plugin_api/task/collaboration.py").exists()


def test_dsl_engine_lives_entirely_in_l6():
    base = SOURCE / "core/task/context_collab"
    assert not (base / "l5_methods/collaboration_runtime").exists()
    runtime = base / "l6_products/collaboration_runtime"
    for name in (
        "commands",
        "interpreter",
        "program",
        "proposals",
        "registry",
        "state",
        "views",
        "worker",
    ):
        assert (runtime / (name + ".py")).is_file()
    for path in base.rglob("*.py"):
        assert "l5_methods.collaboration_runtime" not in path.read_text(), path
