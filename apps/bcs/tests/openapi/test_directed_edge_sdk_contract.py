"""Shared SDK wire fixtures must conform to the authoritative HTTP schema."""
import json
from pathlib import Path
import sys

import jsonschema
import pytest

BCS_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BCS_ROOT))
from scripts.validate_openapi_contract import load_contract

BASE = "/api/v1/collaboration/edges/directed/{from_bot_id}/{to_bot_id}"
FIXTURES = json.loads((BCS_ROOT / "api-contracts/edges/directed/v1/rest-fixtures.json").read_text())


@pytest.mark.parametrize("case", FIXTURES, ids=lambda case: case["name"])
def test_shared_sdk_wire_fixture(case):
    doc = load_contract(BCS_ROOT / "api-contracts/v1", entrypoint="internal.yaml")
    method = case["method"].lower()
    path = BASE + ("/revoke" if method == "post" else "")
    schema = doc["paths"][path][method]["responses"][str(case["http_status"])]["content"]["application/json"]["schema"]
    jsonschema.validate(case["response"], schema)
    assert case["response"]["request_id"] != case["response"]["traceId"]
    if case["http_status"] == 200:
        expected = {"from_bot_id", "to_bot_id", "env"} | ({"effective"} if method == "get" else {"status", "outcome"})
        assert set(case["response"]["data"]) == expected


def test_shared_fixtures_cover_lifecycle_and_errors():
    cases = {case["name"] for case in FIXTURES}
    assert len(FIXTURES) == len(cases) == 12
    assert cases == {"get-effective", "get-ineffective", "grant-created", "grant-reactivated",
                     "grant-unchanged", "revoke-revoked", "revoke-unchanged", "revoke-absent",
                     "invalid_request", "unauthenticated", "forbidden", "internal_error"}
