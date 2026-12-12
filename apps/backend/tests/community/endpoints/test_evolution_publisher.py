"""Register the live private CI route in the endpoint coverage gate."""

from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    headers,
    seed_control,
)
from tests.community.factories.evolution_release import (
    AUTH,
    EVAL_AUTH,
    EVAL_PUBLISH,
    PUBLISH,
    configure_publisher,
    evaluator_release,
    release,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)


@endpoint_test(
    method="POST",
    path=PUBLISH,
    scenario="rsi_publisher_first_release",
    input=CaseInput(headers=AUTH, json_body=release()),
    seed=configure_publisher,
    expect=ExpectSuccess(status=201),
)
def test_first_release(): ...


@endpoint_test(
    method="POST",
    path=PUBLISH,
    scenario="rsi_publisher_missing_token",
    input=CaseInput(json_body=release()),
    seed=configure_publisher,
    expect=ExpectError(status=401),
)
def test_missing_token(): ...


def seed_catalog(world):
    seed_control(world)
    configure_publisher(world)


for _ok in (True, False):
    endpoint_test(
        method="POST",
        path=EVAL_PUBLISH,
        scenario="rsi_publisher_evaluator"
        if _ok
        else "rsi_publisher_evaluator_reject_strategy_token",
        input=CaseInput(
            headers=EVAL_AUTH if _ok else AUTH, json_body=evaluator_release()
        ),
        seed=configure_publisher,
        expect=ExpectSuccess(status=201) if _ok else ExpectError(status=401),
    )(lambda: None)
    endpoint_test(
        method="GET",
        path="/openapi/v1/bots/{bot_id}/evolution/evaluators",
        scenario="rsi_control_evaluators"
        if _ok
        else "rsi_control_evaluators_requires_login",
        input=CaseInput(
            path_params={"bot_id": BOT},
            query_params={"entity_id": ENTITY, "user_id": OWNER},
            headers=headers() if _ok else {},
        ),
        seed=seed_catalog,
        expect=ExpectSuccess(status=200, json_contains={"data": {"evaluators": []}})
        if _ok
        else ExpectError(status=401),
    )(lambda: None)
