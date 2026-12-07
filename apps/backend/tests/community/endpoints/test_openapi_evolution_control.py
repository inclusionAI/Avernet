"""RSI controls exercise the shared login/Bot gates and fail-closed Backend configuration."""

from agentclaw.community.adapters.http.openapi_v1.authorization_rules_evolution import (
    BASE,
    OPERATIONS,
)
from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    headers,
    seed_control,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    endpoint_test,
)


_PATH_PARAMS = {
    "bot_id": BOT,
    "run_id": "fixture-run",
}


def _declare():
    """The framework owns invocation of each declared endpoint."""


_REVIEW = dict(decision="approve", reason="checked", revision="sha256:" + "a" * 64,
               expected_parent="sha256:" + "b" * 64)

for _method, _suffix in OPERATIONS:
    if _suffix == "/evaluators":  # Backend only; covered in test_evolution_publisher.
        continue
    _payload = None
    if _method == "PUT":
        _payload = {"bindings": []}
    elif _suffix.endswith("/review"):
        _payload = _REVIEW
    elif _method == "POST":
        _payload = (
            {"binding_id": "fixture-binding"}
            if _suffix == "/runs"
            else {"reason": "fixture cancel"}
        )
    for _allowed in (True, False):
        endpoint_test(
            method=_method,
            path=BASE + _suffix,
            scenario="rsi_control_disabled_without_configuration"
            if _allowed
            else "rsi_control_requires_system_login",
            input=CaseInput(
                path_params=_PATH_PARAMS,
                query_params={"entity_id": ENTITY, "user_id": OWNER},
                headers=headers() if _allowed else {},
                json_body=_payload,
            ),
            seed=seed_control,
            expect=ExpectError(status=503 if _allowed else 401),
        )(_declare)


for _method, _suffix, _body in (
    ("GET", "/bindings", None),
    ("PUT", "/bindings", {"bindings": []}),
    ("POST", "/runs", {"binding_id": "test"}),
    ("POST", "/runs/{run_id}/review", _REVIEW),
):
    endpoint_test(
        method=_method,
        path=BASE + _suffix,
        scenario="authenticated_nonmember_cannot_access_rsi",
        input=CaseInput(
            path_params=_PATH_PARAMS,
            query_params={"entity_id": ENTITY, "user_id": "outsider"},
            headers=headers("outsider"),
            json_body=_body,
        ),
        seed=seed_control,
        # The shared Bot gate conceals other users' Bots.
        expect=ExpectError(status=404),
    )(_declare)
