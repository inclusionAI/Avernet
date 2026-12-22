"""Registered public cases use real identity verification, DB and count service."""
import time
from secrets import token_hex
from types import SimpleNamespace

import jwt

from agentclaw.community.utils.gateway_principal_config import init_principal_verifier_config
from tests.community.factories.file_count import seed_file_count, seed_effective_file_count
from tests.community.framework import CaseInput, ExpectError, ExpectSuccess, endpoint_test

_KEY = token_hex(32)
_NOW = int(time.time())
_HEADERS = {"X-Avernet-Principal": jwt.encode({
    "iss": "gateway", "aud": "backend", "iat": _NOW, "exp": _NOW + 3600,
    "principals": [{"type": "user", "subject": {"id": "ignore_owner", "username": "owner@example.test"}}],
}, _KEY, algorithm="HS256")}
_PATH = "/openapi/v1/bots/{bot_id}/file-count"
_QUERY = {"user_id": "ignore_owner", "path": "/workspace"}


def _seed(world, *, mode="raw", failed=False, timeout_seconds=2.0):
    class PrincipalKeyResolver:
        def get_secret(self, _):
            return SimpleNamespace(secret_user="dummy", secret_value=_KEY)

    init_principal_verifier_config(PrincipalKeyResolver(), "test-key", strict=False)
    if mode == "effective":
        seed_effective_file_count(world, timeout_seconds=timeout_seconds)
    else:
        seed_file_count(world, success=not failed)


def _assert_counts(response, world):
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport

    data = response.json()["data"]
    item, = data["results"]
    invoke, = world.get(DeviceAdapterTransport).calls_to("invoke")
    assert invoke.args[0]["device_uuid"] == "replica-a"
    assert invoke.args[2] == "/api/file/count"
    assert item["status"] == ("success" if data["success"] else "failed")
    expected = (4, 2) if data.get("count_mode") == "effective" else (0, 0)
    assert (item["file_count"], item["skills_local_file_count"]) == (expected if data["success"] else (None, None))
    assert response.json()["code"] == 200000


@endpoint_test(method="GET", path=_PATH, scenario="happy",
               input=CaseInput(headers=_HEADERS, query_params=_QUERY, path_params={"bot_id": "ignore-bot"}),
               seed=_seed, expect=ExpectSuccess(status=200), extra_assertions=(_assert_counts,))
def public_file_count_raw():
    """Existing raw capability is exposed through verified public identity."""


@endpoint_test(method="GET", path=_PATH, scenario="effective",
               input=CaseInput(headers=_HEADERS, query_params={**_QUERY, "path": ".", "count_mode": "effective"},
                               path_params={"bot_id": "ignore-bot"}),
               seed=lambda world: _seed(world, mode="effective"),
               expect=ExpectSuccess(status=200), extra_assertions=(_assert_counts,))
def public_file_count_effective():
    """Saved rules and local subset traverse the real count service."""


@endpoint_test(method="GET", path=_PATH, scenario="engine_failed",
               input=CaseInput(headers=_HEADERS, query_params=_QUERY, path_params={"bot_id": "ignore-bot"}),
               seed=lambda world: _seed(world, failed=True),
               expect=ExpectSuccess(status=200), extra_assertions=(_assert_counts,))
def public_file_count_engine_failed():
    """A completed query retains per-instance failures in its public data."""


def _assert_invalid_budget_never_calls_engine(response, world):
    from agentclaw.community.plugin_api.device_adapter_transport import DeviceAdapterTransport

    assert not world.get(DeviceAdapterTransport).calls_to("invoke")


@endpoint_test(method="GET", path=_PATH, scenario="invalid_timeout",
               input=CaseInput(headers=_HEADERS, query_params={**_QUERY, "timeout_seconds": 0},
                               path_params={"bot_id": "ignore-bot"}),
               seed=_seed, expect=ExpectError(status=422, json_contains={"code": 422000, "data": None}),
               extra_assertions=(_assert_invalid_budget_never_calls_engine,))
def public_file_count_invalid_timeout():
    """Reject an invalid scan budget before invoking any Engine instance."""


_PREFLIGHT = "/openapi/v1/bots/{bot_id}/publish/precheck"


def _preflight_input(stage):
    return CaseInput(headers=_HEADERS, query_params={"user_id": "ignore_owner"},
                     path_params={"bot_id": "ignore-bot"}, json_body={"stage": stage})


def _assert_preflight(response, world):
    data = response.json()["data"]
    count, links = data["items"]
    assert data["status"] == data["decision"] == "PASS"
    assert count["result"]["file_count"] == 4
    assert count["status"] == links["status"] == "PASS"
    assert links["execution_status"] == "SKIPPED"
    assert data["summary"]["passed"] == 1 and data["summary"]["skipped"] == 1


@endpoint_test(method="POST", path=_PREFLIGHT, scenario="happy", input=_preflight_input("verify"),
               seed=lambda world: _seed(world, mode="effective", timeout_seconds=10.0),
               expect=ExpectSuccess(status=200),
               extra_assertions=(_assert_preflight,))
def public_precheck():
    """Preflight reads effective draft counts without requiring a deployed instance."""


@endpoint_test(method="POST", path=_PREFLIGHT, scenario="invalid_stage", input=_preflight_input("draft"),
               seed=_seed, expect=ExpectError(status=422))
def public_precheck_requires_target_stage():
    """Draft cannot be a publication target."""
