import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_no_backend_dependency_and_transport_free_core():
    for base in (ROOT / "src", ROOT / "tests", ROOT.parents[1] / "packages/genome-contracts/src"):
        for path in base.rglob("*.py"):
            assert len(path.read_text().splitlines()) <= 1000, path
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    imports = [node.module or ""]
                elif isinstance(node, ast.Import):
                    imports = [item.name for item in node.names]
                else:
                    continue
                assert not any(i.startswith("agentclaw") for i in imports), path
                if path.is_relative_to(ROOT / "src/avernet_evolution/core"):
                    assert not any(
                        i.split(".")[0] in {"fastapi", "starlette", "httpx", "aiohttp", "os"} for i in imports
                    ), path
