"""Exercise private worker polling and fenced completion through the real HTTP/SQL path."""

from hashlib import sha256
from secrets import token_hex
from time import time

from agentclaw.community.api.evolution_run_service import (
    EvolutionRunServiceProtocol,
    key,
)
from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.evolution_control import BOT, ENTITY
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

LANE = "/api/internal/evolution-worker/v1"
TOKEN = token_hex(32)
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RUN, ATTEMPT = "a" * 32, "b" * 32
REPORT = {"error": "execution_unconfirmed"}


def scope():
    return key(get_current_env(), DEFAULT_AVERNET_TENANT, ENTITY, BOT)


def configure(world):
    world.injector.binder.bind(
        EvolutionControlConfig,
        to=EvolutionControlConfig(
            catalog_source="backend",
            builtin_data_tenant=DEFAULT_AVERNET_TENANT,
            smoke_env=get_current_env(),
            smoke_entity=ENTITY,
            smoke_bot=BOT,
            smoke_strategy_image="registry.test/strategy@sha256:" + "1" * 64,
            smoke_evaluator_image="registry.test/evaluator@sha256:" + "2" * 64,
            worker_token_sha256=sha256(TOKEN.encode()).hexdigest(),
        ),
    )


def running(world):
    configure(world)
    now = int(time())
    with (
        avernet_tenant_scope(DEFAULT_AVERNET_TENANT),
        world.get(DatabasePlugin).transactional_orm_session() as session,
    ):
        session.add(
            EvolutionRunModel(
                id=RUN,
                scope=scope(),
                submission=key(RUN),
                fingerprint=key({}),
                created=now,
                deadline=now + 600,
                state="running",
                fence=ATTEMPT,
                payload={"stage": "strategy"},
            )
        )


def read_run(world):
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        return world.get(EvolutionRunServiceProtocol).journal_port().get(scope(), RUN)


def recorded_failure(response, world):
    row = read_run(world)
    assert row["state"] == "failed"
    assert row["payload"]["reason"] == "execution_unconfirmed"
    assert row["fence"] != ATTEMPT


def still_running(response, world):
    row = read_run(world)
    assert row["state"] == "running" and row["fence"] == ATTEMPT
    assert "reason" not in row["payload"]


@endpoint_test(
    method="POST",
    path=LANE + "/claim",
    scenario="worker_empty_queue",
    seed=configure,
    input=CaseInput(headers=AUTH),
    expect=ExpectSuccess(status=204),
)
def empty_queue(): ...


@endpoint_test(
    method="POST",
    path=LANE + "/claim",
    scenario="worker_requires_credential",
    seed=configure,
    expect=ExpectError(status=401),
)
def unauthorized_claim(): ...


@endpoint_test(
    method="POST",
    path=LANE + "/runs/{run}/{attempt}/finish",
    scenario="worker_report_accepted",
    seed=running,
    input=CaseInput(
        path_params={"run": RUN, "attempt": ATTEMPT}, headers=AUTH, json_body=REPORT
    ),
    expect=ExpectSuccess(status=204),
    extra_assertions=(recorded_failure,),
)
def accepted_report(): ...


@endpoint_test(
    method="POST",
    path=LANE + "/runs/{run}/{attempt}/finish",
    scenario="worker_stale_attempt",
    seed=running,
    input=CaseInput(
        path_params={"run": RUN, "attempt": "c" * 32}, headers=AUTH, json_body=REPORT
    ),
    expect=ExpectError(status=409),
    extra_assertions=(still_running,),
)
def stale_report(): ...
