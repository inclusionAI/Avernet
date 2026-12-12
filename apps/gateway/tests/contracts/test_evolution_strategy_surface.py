"""The public API forwards Bot operations, not publisher or worker traffic."""

import json
from pathlib import Path

import yaml

from gateway.community.core.forwarding import DomainMap

CONFIGS = Path(__file__).resolve().parents[2] / "configs"
BASE = "/openapi/v1/bots/{bot_id}/evolution"


def test_strategy_selection_and_execution_surface():
    paths = json.loads((CONFIGS / "schemas/bots.openapi.json").read_text())["paths"]
    config = yaml.safe_load((CONFIGS / "application.yaml").read_text())["user_config"]
    domains = DomainMap.from_config(
        config["upstreams"], variables=config["upstream_vars"]
    )
    expected_operations = {
        "evaluators": {"get"},
        "strategies": {"get"},
        "bindings": {"get", "put"},
        "runs": {"get", "post"},
        "runs/{run_id}": {"get"},
        "runs/{run_id}/review": {"post"},
        "runs/{run_id}/candidates": {"get"},
        "runs/{run_id}/evidence": {"get"},
        "runs/{run_id}/strategy-output": {"get"},
        "runs/{run_id}:cancel": {"post"},
    }
    # One scoped review operation; no standalone RSI queue, promotion or Apply API.
    assert {p for p in paths if p.startswith(f"{BASE}/")} == {
        f"{BASE}/{suffix}" for suffix in expected_operations
    }
    for suffix, methods in expected_operations.items():
        template = f"{BASE}/{suffix}"
        assert set(paths[template]) == methods
        path = template.format(bot_id="bot-1", run_id="run-1")
        domain = domains.http_domain_for(path)
        assert domain.server.name == "backend"
        assert domain.upstream_path(path) == path
    for suffix, method in [
        ("refs", "get"),
        ("drift", "get"),
        ("revisions/{rev}/diff", "get"),
        ("baseline:initialize", "post"),
    ]:
        template = f"/openapi/v1/bots/{{bot_id}}/genome/{suffix}"
        assert set(paths[template]) == {method}
        path = template.format(bot_id="bot-1", rev="candidate-1")
        domain = domains.http_domain_for(path)
        assert domain.server.name == "backend"
        assert domain.upstream_path(path) == path
    for suffix, method, header in [
        ("bindings", "put", "If-Match"),
        ("runs", "post", "Idempotency-Key"),
    ]:
        parameters = paths[f"{BASE}/{suffix}"][method]["parameters"]
        assert any(
            p["name"] == header and p["in"] == "header" and p["required"]
            for p in parameters
        )
    for private in [
        "/api/internal/evolution-publisher/v1/strategies",
        "/api/internal/evolution-publisher/v1/evaluators",
        "/api/internal/evolution-worker/v1/claim",
        "/api/internal/evolution-worker/v1/runs/example/attempt/finish",
        "/openapi/v1/evolution/strategies",
        "/openapi/v1/evolution/jobs/jobs:claim",
    ]:
        assert private not in paths
        assert domains.http_domain_for(private) is None
