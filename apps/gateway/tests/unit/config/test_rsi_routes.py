"""Every published RSI operation uses the signed, user-required Backend route."""

import json
import re
from pathlib import Path

import yaml

from gateway.community.core.authn import RouteSecurity
from gateway.community.core.forwarding import DomainMap
from gateway.community.spi.authn import Presence, PrincipalType


def test_mounted_rsi_uses_user_routes():
    configs = Path(__file__).resolve().parents[3] / "configs"
    config = yaml.safe_load((configs / "application.yaml").read_text())["user_config"]
    domains = DomainMap.from_config(
        config["upstreams"], variables=config["upstream_vars"]
    )
    security = RouteSecurity.from_table(config["route_security"])
    paths = json.loads((configs / "schemas/bots.openapi.json").read_text())["paths"]
    operations = set()
    for template, methods in paths.items():
        if not template.startswith("/openapi/v1/rsi/"):
            continue
        path = re.sub(r"\{[^}]+\}", "sample", template)
        domain = domains.http_domain_for(path)
        assert domain and domain.server.name == "backend"
        assert domain.upstream_path(path) == path
        for method, detail in methods.items():
            assert (
                security.resolve(method.upper(), path)[PrincipalType.USER]
                is Presence.REQUIRED
            )
            operations.add(detail["operationId"])
    assert {
        "rsi_upload",
        "rsi_publish",
        "rsi_run_create",
        "rsi_append",
        "rsi_review",
        "rsi_apply",
        *{
            f"rsi_bot_{kind}_{action}"
            for kind in ("benchmarks", "evaluators")
            for action in ("list", "show", "version", "publish", "activate")
        },
    } <= operations
