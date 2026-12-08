"""The three bodyless, same-Provider directed relationship contracts."""
import sys
from pathlib import Path

import jsonschema
import pytest

BCS_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BCS_ROOT))
from scripts.validate_openapi_contract import load_contract, validate_contract

BASE = "/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}"


def contract():
    return load_contract(BCS_ROOT / "api-contracts/v1", entrypoint="internal.yaml")


@pytest.mark.parametrize("path,method", [(BASE, "get"), (BASE, "put"), (BASE + "/revoke", "post")])
def test_provider_admin_only_no_body_or_client_environment(path, method):
    doc = contract()
    assert validate_contract(doc, path_prefix="/api/v1/collaboration/") == []
    item = doc["paths"][path]
    op = item[method]
    assert op["security"] == [{"ProviderAdminBearer": []}]
    assert op["x-avernet-security"] == {}
    assert "requestBody" not in op
    params = item.get("parameters", []) + op.get("parameters", [])
    assert {(p["in"], p["name"]) for p in params} == {("path", "from_bot_id"), ("path", "to_bot_id")}
    assert set(op["responses"]) == {"200", "400", "401", "403", "500"}


def test_get_exposes_only_effectiveness_not_storage_lifecycle_or_internal_id():
    schema = contract()["paths"][BASE]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    for effective in (True, False):
        data = {"from_bot_id": "A", "to_bot_id": "B", "env": "test", "effective": effective}
        envelope = {"code": 20000, "message": "OK", "request_id": "request-1", "data": data}
        jsonschema.validate(envelope, schema)
        for field in ("edge_id", "status", "outcome", "allowed", "is_friend"):
            with pytest.raises(jsonschema.ValidationError):
                jsonschema.validate({**envelope, "data": {**data, field: "unexpected"}}, schema)
