"""Real HTTP, binding CAS and SQL lifecycle; replace only external task I/O and Genome read."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.api.evolution_run_service import EvolutionRunServiceProtocol
from agentclaw.community.di.clawevolve_tasks import TASKS, native_result
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.di.evolution_dispatch import EvolutionDispatcher
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    headers,
    seed_control,
)


@pytest.mark.parametrize(
    "scenario", ["complete", "cancel", "lost", "expired", "cancel_inflight"]
)
def test_native(world, app_with_testing_modules, monkeypatch, scenario):
    seed_control(world)
    config = EvolutionControlConfig(
        catalog_source="backend",
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=get_current_env(),
        smoke_bot=BOT,
        smoke_entity=ENTITY,
        clawevolve_enabled=True,
        clawevolve_space="42",
    )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    client = TestClient(app_with_testing_modules)

    def call(method, path, **kw):
        return client.request(
            method,
            f"/openapi/v1/bots/{BOT}/evolution" + path,
            params=dict(user_id=OWNER, entity_id=ENTITY),
            headers=headers() | {"If-Match": '""'},
            **kw,
        )

    assert (
        call("GET", "/strategies").json()["data"]["strategies"][0]["id"]
        == "clawevolve/bot-evolution"
    )
    assert not call("GET", "/evaluators").json()["data"]["evaluators"]
    binding = dict(
        id="ce",
        strategy="clawevolve/bot-evolution@2.0.0",
        evaluator="clawevolve/native-bench@1.0.0",
        verification_profile="clawevolve-native@1",
        allowed_genes=["persona/SOUL.md"],
        budget=dict(max_usd=0, max_wall_clock_s=10800),
        params={"goal": "hello", "max_rounds": 1},
    )
    for bad in (
        {"verification_profile": "eval-only/test"},
        {"params": {}},
        {"evaluator": "other@1"},
    ):
        assert (
            call("PUT", "/bindings", json={"bindings": [binding | bad]}).status_code
            == 422
        )
    assert call("PUT", "/bindings", json={"bindings": [binding]}).status_code == 200
    service = world.get(EvolutionRunServiceProtocol)
    monkeypatch.setattr(
        service.registry,
        "get_revision",
        lambda *_: SimpleNamespace(revision=SimpleNamespace(id="parent")),
    )

    def submit():
        return call("POST", "/runs", json={"binding_id": "ce"}).json()["data"]["run"]

    rid = submit()
    assert submit() == rid
    calls = []

    async def request(row, method, path, query, body):
        calls.append((method, path))
        assert query["space_id"] == "42"
        task = dict(
            task_id="EV-short",
            task_name="RSI run_" + rid,
            created_by=OWNER,
            user_id=OWNER,
            bot_id=BOT,
            task_type="full",
            config={"goal": "hello", "maxRounds": 1},
            status="running",
        )
        if method == "POST" and path == TASKS:
            assert body["taskName"] == task["task_name"] and body["goal"] == "hello"
            if scenario == "cancel_inflight":
                assert (
                    call("POST", "/runs/" + rid + ":cancel", json={}).status_code == 200
                )
            if scenario == "lost":
                raise TimeoutError
            return task
        if path == TASKS:
            return {"totalPages": 1, "tasks": [task]}
        if path.endswith("/cancel"):
            return {
                "cancellation": dict(
                    status="remote_stopped", transport="baas_execute_command"
                )
            }
        return task | {
            "status": "running"
            if scenario in ("cancel", "expired", "cancel_inflight")
            else "completed",
            "steps": [
                dict(
                    stepId="step",
                    taskId="EV-short",
                    roundNo=1,
                    stepType="optimize",
                    status="running"
                    if scenario in ("cancel", "expired", "cancel_inflight")
                    else "succeeded",
                    output=dict(
                        benchDecision="passed",
                        accepted=True,
                        promotionStatus="succeeded",
                    ),
                )
            ],
        }

    dispatcher = world.get(EvolutionDispatcher)
    dispatcher.native_request = request
    assert asyncio.run(dispatcher.dispatch_once(None))

    def read():
        return call("GET", "/runs/" + rid).json()["data"]["run"]

    assert read()["status"] == (
        "cancelled" if scenario == "cancel_inflight" else "running"
    ), read()
    if scenario == "cancel":
        assert call("POST", "/runs/" + rid + ":cancel", json={}).status_code == 200
    import time

    later = time.time() + (11000 if scenario == "expired" else 40)
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.evolution_runs.time",
        lambda: later,
    )
    asyncio.run(dispatcher.dispatch_once(None))
    result = read()
    assert (
        result["candidate_count"] == 0 and result["summary"]["task_id"] == "EV-short"
    ), result
    assert calls.count(("POST", TASKS)) == 1
    if scenario in ("cancel", "expired", "cancel_inflight"):
        assert (
            result["status"] == ("failed" if scenario == "expired" else "cancelled")
            and result["summary"]["stop_status"] == "runner_stop_acknowledged"
        )
    else:
        assert (
            result["status"] == "completed"
            and result["summary"]["effect"] == "保留本轮改动"
        )


def test_report_requires_confirmed_effect():
    step = dict(
        taskId="t", stepId="s", roundNo=1, stepType="optimize", status="succeeded"
    )
    task = dict(task_id="t", status="completed", steps=[step])
    for decision, effect in [
        ("not_improved", "沿用基线"),
        ("bench_failed", "评测未完成，沿用基线"),
    ]:
        step["output"] = dict(
            benchDecision=decision, accepted=False, promotionStatus="not_started"
        )
        assert native_result(task)["effect"] == effect
    step["output"]["benchDecision"] = "passed"
    with pytest.raises(ValueError):
        native_result(task)
