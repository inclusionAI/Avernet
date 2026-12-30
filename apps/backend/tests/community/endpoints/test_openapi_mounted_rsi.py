"""Signed mounted operations through the assembled app and its deployment seam.

Keep an independent path and status table. Live storage and journal behaviour
are tested separately in the mounted control suite.
"""

import re
import time
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest

from agentclaw.community.adapters.http.openapi_v1.dependencies import PRINCIPAL_HEADER
from agentclaw.community.api.rsi_control_service import RsiControl
from agentclaw.community.utils.gateway_principal_config import (
    init_principal_verifier_config,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)
from tests.community.framework.registry import ENDPOINT_CASES
from tests.community.framework.runner import _run_case

_OWNER = "mounted-owner"
_KEY = uuid4().hex + uuid4().hex
_PREFIX = "/openapi/v1/rsi"
_OPERATIONS = {
    "datasets": "GET /datasets",
    "dataset_create": "POST /datasets",
    "dataset": "GET /datasets/{dataset_id}",
    "dataset_refresh": "POST /datasets/{dataset_id}/versions",
    "dataset_versions": "GET /datasets/{dataset_id}/versions",
    "dataset_version": "GET /datasets/{dataset_id}/versions/{version_id}",
    "feedback": "GET /evaluations/{eid}/feedback",
    "inputs": "GET /inputs",
    "upload": "POST /inputs",
    "input": "GET /inputs/{input_id}",
    "archive": "DELETE /inputs/{input_id}",
    "strategies": "GET /strategies",
    "publish": "POST /strategies",
    "strategy": "GET /strategies/{sid}",
    "versions": "GET /strategies/{sid}/versions",
    "version_create": "POST /strategies/{sid}/versions",
    "version": "GET /strategies/{sid}/versions/{version}",
    "release": "GET /strategies/{sid}/releases/{release_id}",
    "metrics": "GET /strategies/{sid}/metrics",
    "rollback": "POST /strategies/{sid}:rollback",
    "enable": "POST /strategies/{sid}:enable",
    "disable": "POST /strategies/{sid}:disable",
    "tasks": "GET /tasks",
    "task": "GET /tasks/{tid}",
    "compare_tasks": "GET /experiments/compare",
    "presets": "GET /task-configs",
    "preset_create": "POST /task-configs",
    "preset_versions": "GET /task-configs/{pid}/versions",
    "preset_save": "POST /task-configs/{pid}/versions",
    "task_template": "GET /task-templates/{kind}",
    "task_preview": "POST /task-config:preview",
    "runs": "GET /runs",
    "run_create": "POST /runs",
    "run": "GET /runs/{rid}",
    "events": "GET /runs/{rid}/events",
    "resources": "GET /runs/{rid}/resources",
    "strategy_input": "GET /runs/{rid}/strategy-input",
    "strategy_output": "GET /runs/{rid}/strategy-output",
    "candidates": "GET /runs/{rid}/candidates",
    "candidate": "GET /runs/{rid}/candidates/{cid}",
    "diff": "GET /runs/{rid}/candidates/{cid}/diff",
    "artifacts": "GET /runs/{rid}/artifacts",
    "artifact": "GET /runs/{rid}/artifacts/{aid}",
    "cancel": "POST /runs/{rid}:cancel",
    "retry": "POST /runs/{rid}:retry",
    "clone": "POST /runs/{rid}:clone",
    "result": "GET /runs/{rid}/result",
    "review": "POST /runs/{rid}/review",
    "delivery": "GET /runs/{rid}/delivery",
    "create_pr": "POST /runs/{rid}:create-pr",
    "apply": "POST /runs/{rid}:apply",
    "evaluators": "GET /evaluators",
    "profiles": "GET /evaluation-profiles",
    "bot_profiles_list": "GET /bot/evaluation-profiles",
    "bot_profiles_create": "POST /bot/evaluation-profiles",
    "bot_profiles_show": "GET /bot/evaluation-profiles/{profile_id}",
    "bot_profiles_transition": "POST /bot/evaluation-profiles/{profile_id}:transition",
    "bot_benchmarks_list": "GET /bot/benchmarks",
    "bot_benchmarks_publish": "POST /bot/benchmarks",
    "bot_benchmarks_show": "GET /bot/benchmarks/{name}",
    "bot_benchmarks_version": "GET /bot/benchmarks/{name}/versions/{version}",
    "bot_benchmarks_activate": "POST /bot/benchmarks/{name}:activate",
    "bot_evaluators_list": "GET /bot/evaluators",
    "bot_evaluators_publish": "POST /bot/evaluators",
    "bot_evaluators_show": "GET /bot/evaluators/{name}",
    "bot_evaluators_version": "GET /bot/evaluators/{name}/versions/{version}",
    "bot_evaluators_activate": "POST /bot/evaluators/{name}:activate",
    "evaluations": "GET /runs/{rid}/evaluations",
    "append": "POST /runs/{rid}/evaluations",
    "evaluation": "GET /evaluations/{eid}",
    "cases": "GET /evaluations/{eid}/cases",
    "case": "GET /evaluations/{eid}/cases/{case_id}",
    "comparison": "GET /evaluations/{eid}/comparison",
    "eval_retry": "POST /evaluations/{eid}:retry",
    "eval_cancel": "POST /evaluations/{eid}:cancel",
}

_CATALOG_BODIES = {
    "dataset_create": {
        "name": "history",
        "source": {
            "kind": "git",
            "repository": "archive",
            "ref": "main",
            "path": "tasks",
        },
    },
    "dataset_refresh": {},
    "bot_profiles_create": {"evaluation_id": "sample"},
    "bot_profiles_transition": {"status": "active", "reason": "tested"},
    "bot_benchmarks_publish": {
        "name": "sample-name",
        "version": "1",
        "cases": [{"case_id": "greet", "turns": ["Say hello"], "keywords": ["hello"]}],
    },
    "bot_evaluators_publish": {
        "name": "sample-name",
        "version": "1",
        "rule": {"kind": "keywords"},
    },
    "bot_benchmarks_activate": {"version": "1"},
    "bot_evaluators_activate": {"version": "1"},
}
_IF_MATCH = {
    "preset_save",
    "bot_profiles_transition",
    "version_create",
    "rollback",
    "bot_benchmarks_activate",
    "bot_evaluators_activate",
}
_CREATED = {
    "preset_create",
    "preset_save",
    "bot_profiles_create",
    "upload",
    "publish",
    "version_create",
    "bot_benchmarks_publish",
    "bot_evaluators_publish",
}
_ACCEPTED = {
    "dataset_create",
    "dataset_refresh",
    "run_create",
    "append",
    "retry",
    "clone",
    "cancel",
    "eval_retry",
    "eval_cancel",
}


class _Resolver:
    def get_secret(self, name):
        return SimpleNamespace(secret_user="gateway", secret_value=_KEY)


class _Deployment:
    """Observe the values passed by the adapter without starting external workers."""

    def execute_mounted_request(
        self, actor, operation, ids, query, body, files, key, etag
    ):
        assert actor.owner == _OWNER and actor.tenant
        assert query["user_id"] == _OWNER
        assert key == "request-" + operation
        if operation in _IF_MATCH:
            assert etag == "current"
        if operation in _CATALOG_BODIES:
            assert body == _CATALOG_BODIES[operation] and not files
        if operation == "upload":
            assert body == {"name": "sample"}
            assert files == {"file": ("example.txt", b"sample")}
        if operation == "run_create":
            assert body["execution_mode"] == "strategy_only"
        return {"operation": operation, "identifiers": ids, "owner": actor.owner}


def _closed(world):
    init_principal_verifier_config(_Resolver(), "endpoint-key", strict=False)


def _configured(world):
    _closed(world)
    world.injector.binder.bind(RsiControl, to=_Deployment())


def _register(operation, route):
    method, suffix = route.split()
    path = _PREFIX + suffix
    params = {name: "sample-" + name for name in re.findall(r"{(\w+)}", suffix)}
    now = int(time.time())
    claims = {
        "iss": "gateway",
        "aud": "backend",
        "iat": now,
        "exp": now + 3600,
        "principals": [
            {
                "type": "user",
                "subject": {"id": _OWNER, "username": "owner@example.test"},
            }
        ],
    }
    headers = {
        PRINCIPAL_HEADER: jwt.encode(claims, _KEY, algorithm="HS256"),
        "Idempotency-Key": "request-" + operation,
    }
    if operation in _IF_MATCH:
        headers["If-Match"] = '"current"'
    parts = {}
    if operation in _CATALOG_BODIES:
        parts = {"json_body": _CATALOG_BODIES[operation]}
    elif operation == "upload":
        parts = {
            "form_data": {"name": "sample"},
            "files": [("file", ("example.txt", b"sample"))],
        }
    elif operation == "run_create":
        parts = {
            "json_body": {
                "execution_mode": "strategy_only",
                "strategy_ref": "example@1.0.0",
            }
        }
    value = CaseInput(
        path_params=params, query_params={"user_id": _OWNER}, headers=headers, **parts
    )
    status = 202 if operation in _ACCEPTED else 201 if operation in _CREATED else 200
    expected = {"operation": operation, "identifiers": params, "owner": _OWNER}

    @endpoint_test(
        method=method,
        path=path,
        scenario="mounted_rsi_configured",
        input=value,
        seed=_configured,
        expect=ExpectSuccess(status=status, json_contains={"data": expected}),
    )
    def configured():
        """The authenticated request is dispatched to the expected operation."""

    @endpoint_test(
        method=method,
        path=path,
        scenario="mounted_rsi_unconfigured",
        input=value,
        seed=_closed,
        expect=ExpectError(status=404, json_contains={"message": "resource_not_found"}),
    )
    def unconfigured():
        """An unconfigured deployment must reject the same signed request."""


for _operation, _route in _OPERATIONS.items():
    _register(_operation, _route)


# The shared runner excludes every id containing "rollback". Drive these
# two public cases explicitly so both paths execute under the same fixtures.
@pytest.mark.parametrize(
    "case",
    [c for c in ENDPOINT_CASES if c.path == _PREFIX + "/strategies/{sid}:rollback"],
    ids=lambda c: c.id,
)
def test_mounted_rsi_restore(case, app_with_testing_modules, world):
    _run_case(case, app_with_testing_modules, world)


@pytest.mark.parametrize("operation", ["run_create", "clone"])
def test_repository_wakeup_budget_schema(operation):
    from agentclaw.community.adapters.http.rsi import describe

    method, path = _OPERATIONS[operation].split()
    body = describe(operation, method, _PREFIX + path)["requestBody"]
    schema = body["content"]["application/json"]["schema"]
    budget = schema["properties"]["budget"]
    assert budget["additionalProperties"] is False
    field = budget["properties"]["max_strategy_wakeups"]
    assert field["type"] == "integer"
    assert (field["minimum"], field["maximum"], field["default"]) == (0, 3, 1)


def test_standard_task_contract_distinguishes_preview_and_submission():
    from agentclaw.community.adapters.http.rsi import describe

    for op in ("task_preview", "run_create"):
        method, path = _OPERATIONS[op].split()
        spec = describe(op, method, _PREFIX + path)
        headers = {item["name"] for item in spec["parameters"]}
        assert ("Idempotency-Key" in headers) == (op == "run_create")
        schema = spec["requestBody"]["content"]["application/json"]["schema"]
        assert ("config_version" in schema.get("required", [])) == (
            op == "task_preview"
        )
        fields = schema["properties"]
        assert fields["config_version"]["enum"] == [1]
        assert (
            fields["delivery"]["properties"]["create_pr_after_approval"]["default"]
            is False
        )
        target = fields["target"]["properties"]
        assert target["type"]["enum"] == ["bot", "aicoding"]
        assert {x["type"] for x in target["scope"]["oneOf"]} == {"array", "object"}
