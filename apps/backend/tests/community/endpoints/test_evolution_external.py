"""ClawWeb service callbacks on a delegated RSI run."""

import hmac
import json
from time import time

from agentclaw.community.core.evolution_runs.orm import EvolutionRunModel
from agentclaw.community.core.evolution_runs.protocols import key
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.plugin_api.database import DatabasePlugin
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    delegated_policy,
    seed_control,
)
from tests.community.framework import (
    CaseInput,
    ExpectError,
    ExpectSuccess,
    endpoint_test,
)

_PATH = "/api/internal/evolution/v1/runs/{run_id}/external-events"
_RUN = "a" * 32
_CALLBACK = b"x" * 32
_PAYLOAD = {
    "profile": "clawevolve-delegate@1",
    "space": "42",
    "bot": {"owner_id": OWNER, "bot_id": BOT},
}
_TASK = "registered-task-1"
_EVENT = {"task_id": _TASK, "version": 1, "status": "running", "stage": "plan"}


def _seed_delegated_run(world):
    seed_control(world)
    env = get_current_env()
    config = EvolutionControlConfig(
        catalog_source="backend",
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=env,
        smoke_entity=ENTITY,
        smoke_bot=BOT,
        delegation=delegated_policy(_CALLBACK),
    )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    now = int(time())
    with world.get(DatabasePlugin).transactional_orm_session() as session:
        session.add(
            EvolutionRunModel(
                id=_RUN,
                scope=key(env, DEFAULT_AVERNET_TENANT, ENTITY, BOT),
                submission=key("callback", _RUN),
                fingerprint=key(_PAYLOAD),
                created=now,
                deadline=now + 600,
                state="running",
                fence="fixture-fence",
                payload=_PAYLOAD | {"native_task": {"task_id": _TASK, "version": 0}},
            )
        )


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="accept_delegated_task_progress",
    seed=_seed_delegated_run,
    input=CaseInput(
        path_params={"run_id": _RUN},
        headers={
            "X-RSI-Callback": hmac.digest(
                _CALLBACK,
                (_RUN + "\n" + json.dumps(_EVENT, separators=(",", ":"))).encode(),
                "sha256",
            ).hex()
        },
        json_body=_EVENT,
    ),
    expect=ExpectSuccess(status=200, json_equals={"action": "continue"}),
)
def test_delegated_task_progress(): ...


@endpoint_test(
    method="POST",
    path=_PATH,
    scenario="reject_unsigned_task_progress",
    seed=_seed_delegated_run,
    input=CaseInput(path_params={"run_id": _RUN}, json_body=_EVENT),
    expect=ExpectError(status=401),
)
def test_unsigned_task_progress(): ...
