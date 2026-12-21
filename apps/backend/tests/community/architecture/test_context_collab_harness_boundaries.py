"""G2 owns supervision; L6 supplies a storage adapter and transition contracts."""

import ast
from importlib.util import resolve_name
from pathlib import Path

_COLLAB = (
    Path(__file__).resolve().parents[3]
    / "src/agentclaw/community/core/task/context_collab"
)
_PREFIX = "agentclaw.community.core.task.context_collab"
_HARNESS = _COLLAB / "g2_keep_reliable_live/harness"
_PRODUCT_CONTRACT = f"{_PREFIX}.l6_products.product_profile_service.contracts"


def imports(path):
    package = f"{_PREFIX}." + ".".join(path.relative_to(_COLLAB).parts[:-1])
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level:
                module = resolve_name("." * node.level + module, package)
            yield module
            yield from (f"{module}.{alias.name}" for alias in node.names)


def test_g2_harness_imports_product_contracts_not_storage_or_service_implementations():
    assert (_HARNESS / "service.py").is_file()
    violations = []
    for path in _HARNESS.glob("*.py"):
        for module in imports(path):
            if module.startswith("sqlalchemy") or (
                module.startswith(f"{_PREFIX}.l6_products")
                and module != _PRODUCT_CONTRACT
                and not module.startswith(_PRODUCT_CONTRACT + ".")
            ):
                violations.append(f"{path.name}: {module}")
    assert not violations, "G2 depends on product implementations:\n" + "\n".join(
        violations
    )


def test_g2_policy_and_values_have_no_product_runtime_or_io_dependencies():
    forbidden = (f"{_PREFIX}.l6_products", "sqlalchemy", "asyncio", "httpx")
    for filename in ("policy.py", "recovery.py", "contracts.py"):
        for module in imports(_HARNESS / filename):
            assert not any(
                module == prefix or module.startswith(prefix + ".")
                for prefix in forbidden
            ), f"{filename}: {module}"


def test_l6_storage_reuses_the_g2_policy():
    path = _COLLAB / "l6_products/persistence/collet_harness.py"
    assert f"{_PREFIX}.g2_keep_reliable_live.harness.policy" in set(imports(path))
    assert not any((_COLLAB / "harness").glob("*.py")), "Duplicate root harness remains"
