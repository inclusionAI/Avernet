"""The owner-only Bot policy route resolves to BCS and is published in BCN."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from gateway.community.core.forwarding import DomainMap

_VARS = {
    f"{key}_server_url": f"http://{key}:8080"
    for key in ("backend", "baas", "bcs", "engine_proxy", "bcsfuse", "clawweb")
}


def test_owner_policy_route_and_schema():
    root = Path(__file__).resolve().parents[4] / "configs"
    cfg = yaml.safe_load((root / "application.yaml").read_text())
    dm = DomainMap.from_config(cfg["user_config"]["upstreams"], variables=_VARS)
    bot = "/openapi/v1/collaboration/bots/"
    for suffix in ("mine", "bot:entity/policy"):
        domain = dm.http_domain_for(bot + suffix)
        assert (
            domain
            and domain.server.name == "bcs"
            and domain.upstream_path(bot + suffix) == bot + suffix
        )
    publish = dm.http_domain_for(bot + "b/public")
    assert publish and publish.server.name == "backend"
    spec = json.loads((root / "schemas/bcn.openapi.json").read_text())
    operations = spec["paths"][bot + "{bot_id}/policy"]
    key = "allow_public_workflow_usage"
    for method in ("get", "patch"):
        schema = operations[method]["responses"]["200"]["content"]["application/json"][
            "schema"
        ]
        assert set(schema["properties"]["data"]["properties"]) == {"bot_id", key}
    body = operations["patch"]["requestBody"]["content"]["application/json"]["schema"]
    assert body["properties"][key]["type"] == "boolean" and body["required"] == [key]
    assert key not in spec["components"]["schemas"]["PhysicalBot"]["properties"]


def test_public_group_conflict_example_matches_the_forwarded_envelope():
    root = Path(__file__).resolve().parents[4] / "configs"
    spec = json.loads((root / "schemas/bcn.openapi.json").read_text())
    operations = spec["paths"]["/openapi/v1/collaboration/groups"]["post"]
    content = operations["responses"]["409"]["content"]["application/json"]
    example = content["examples"]["non_public_participant"]["value"]
    assert example["code"] == 40900
    assert example["data"]["error_code"] == "non_public_participant"
    blocking = example["data"]["details"]["blocking_bot_ids"]
    # The gateway relays this body byte for byte, so the published example is
    # the shape the forwarding test preserves.
    assert isinstance(blocking, list) and blocking
