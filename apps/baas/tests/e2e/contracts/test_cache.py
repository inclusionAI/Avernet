"""Public cache write, replacement, and expiry contract."""

from time import monotonic, sleep

import pytest
from avernet_e2e.marker import e2e_case

from .http_contract import expect_json


@e2e_case(
    id="BAAS-CACHE-001",
    layer="service-api",
    suite="baas-config",
    state="ready",
    covers=["POST /api/v1/cache/{key}", "GET /api/v1/cache/{key}"],
    summary="Read a cache entry after write and replacement, then verify expiry returns a cache miss",
)
def test_cache_replacement_expires(baas_api, resource_registry, e2e_recorder):
    key = f"e2e-{e2e_recorder.case_run_id}"
    path = f"/api/v1/cache/{key}"
    missing = expect_json(baas_api.get(path), 404)["detail"]
    e2e_recorder.expect(
        "initial cache miss", missing["error_code"], "CACHE_KEY_NOT_FOUND"
    )

    ttl = 2
    written = expect_json(
        baas_api.post(path, json={"value": "first", "ttl_seconds": ttl})
    )["data"]

    def verify_expired():
        # Expiration is the public removal mechanism for cache entries.
        deadline = monotonic() + ttl + 2
        while monotonic() < deadline:
            response = baas_api.get(path)
            if response.status_code == 404:
                assert response.json()["detail"]["error_code"] == "CACHE_KEY_NOT_FOUND"
                return
            expect_json(response)
            sleep(0.05)
        pytest.fail("cache entry remained readable after its TTL")

    resource_registry.register("cache entry", key, verify_expired)
    e2e_recorder.expect(
        "write acknowledges entry and TTL", written, {"key": key, "ttl_seconds": ttl}
    )
    e2e_recorder.expect(
        "first write is readable",
        expect_json(baas_api.get(path))["data"],
        {"key": key, "value": "first"},
    )

    expect_json(baas_api.post(path, json={"value": "replacement", "ttl_seconds": ttl}))
    e2e_recorder.expect(
        "replacement is readable under the same key",
        expect_json(baas_api.get(path))["data"],
        {"key": key, "value": "replacement"},
    )
