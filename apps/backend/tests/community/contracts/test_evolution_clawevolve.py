"""Real HTTP, binding CAS and SQL lifecycle; replace only external task I/O and Genome read."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.api.evolution_run_service import EvolutionRunServiceProtocol
import hashlib
from secrets import token_hex
from tests.community.factories.evolution_release import (
    AUTH,
    PUBLISH,
    TOKEN,
    descriptor,
    StrategyImageManifest,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
)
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


@pytest.mark.parametrize("scenario", ["complete", "cancel", "catalog"])
def test_native(world, app_with_testing_modules, monkeypatch, scenario):
    catalog = scenario == "catalog"
    if catalog:
        monkeypatch.setenv("SERVER_ENV", "pre")
    seed_control(world)
    if catalog:
        from agentclaw.community.core.repository.protocols.spaces import SpaceRepositoryProtocol

        world.get(SpaceRepositoryProtocol).initialize_personal(user_id=OWNER, env=get_current_env())
    token = token_hex(32)
    image = "registry.test/plugins/ce@sha256:" + "a" * 64
    config = EvolutionControlConfig(
        publisher_token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),
        publisher_tenant=DEFAULT_AVERNET_TENANT,
        publisher_namespace=["examples", "clawevolve"] if catalog else "clawevolve",
        publisher_image_prefix="registry.test/plugins",
        clawevolve_image="" if catalog else image,
        clawevolve_catalog_repo="registry.test/plugins/ce" if catalog else "",
        clawevolve_callback_sha256=hashlib.sha256(token.encode()).hexdigest(),
        catalog_source="backend",
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=get_current_env(),
        smoke_bot=BOT,
        smoke_entity=ENTITY,
        clawevolve_enabled=True,
        clawevolve_space="" if catalog else "42",
    )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    client = TestClient(app_with_testing_modules)

    manifest = StrategyImageManifest(
        sdk=1,
        id="clawevolve/bot-evolution",
        version="2.1.1",
        entrypoint="strategy:Strategy",
    )
    if catalog:
        from unittest.mock import Mock

        releases = Mock()
        releases.lookup.return_value = None
        assert not config.resolve_native(releases, space="42").clawevolve_enabled
        releases.lookup.return_value = {"runtime": {"image": image}}
        assert not config.resolve_native(releases, space="").clawevolve_enabled
        releases.lookup.return_value = {"runtime": {"image": image[:-1]}}
        assert not config.resolve_native(releases, space="42").clawevolve_enabled
        releases.lookup.return_value = {"runtime": {"image": image.replace("/ce@", "/other@")}}
        assert not config.resolve_native(releases, space="42").clawevolve_enabled
    assert (
        client.post(
            PUBLISH, headers=AUTH, json=descriptor(manifest, image, "b" * 40)
        ).status_code
        == 201
    )

    def call(method, path, **kw):
        return client.request(
            method,
            f"/openapi/v1/bots/{BOT}/evolution" + path,
            params=dict(user_id=OWNER, entity_id=ENTITY),
            headers=headers() | {"If-Match": '""'},
            **kw,
        )

    item = call("GET", "/strategies").json()["data"]["strategies"][0]
    assert item["id"] == "clawevolve/bot-evolution"
    assert item["enabled"] and item["conformance"] == "native"
    assert not call("GET", "/evaluators").json()["data"]["evaluators"]
    binding = dict(
        id="ce",
        strategy="clawevolve/bot-evolution@2.1.1",
        evaluator="clawevolve/native-bench@1.0.0",
        verification_profile="clawevolve-delegate@1",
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
    repo = world.get(EvolutionBindingRepositoryProtocol)
    scope = (get_current_env(), DEFAULT_AVERNET_TENANT, ENTITY, BOT)
    draft = repo.get(*scope)
    assert draft["pins"]["ce"] == {
        "strategy": {"ref": binding["strategy"], "image": image},
        "evaluator": {"ref": binding["evaluator"], "image": ""},
    }
    if scenario == "cancel":
        # A binding saved before pin normalization must still dispatch and cancel.
        legacy = draft["pins"]["ce"]
        del legacy["evaluator"]["image"]
        legacy["executor"] = "clawevolve"
        repo.replace(
            *scope, OWNER, draft["etag"], {"bindings": draft["bindings"], "pins": draft["pins"]}
        )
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

    class Provider:
        def execute(self, claim):
            self.job = claim["job"]
            return {
                "sandbox": "local",
                "result": {"kind": "delegated", "task_id": self.job["task_id"]},
            }

    provider = Provider()
    dispatcher = world.get(EvolutionDispatcher)
    assert asyncio.run(dispatcher.dispatch_once(provider))
    assert not asyncio.run(dispatcher.dispatch_once(provider))
    endpoint = "/api/internal/evolution/v1/runs/" + rid + "/external-events"
    data = {
        "task_id": provider.job["task_id"],
        "version": 1,
        "status": "running",
        "stage": "plan",
    }
    assert client.post(endpoint, json=data).status_code == 401

    def send(event):
        return client.post(endpoint, json=event, headers={"X-RSI-Callback": token})

    assert send(data).json() == {"action": "continue"}
    assert send(data).json() == {"action": "continue"}
    assert send(data | {"task_id": "EV-RSI-" + "f" * 24}).status_code == 404
    if scenario == "cancel":
        assert call("POST", "/runs/" + rid + ":cancel", json={}).status_code == 200
        assert send(data).json() == {"action": "stop"}
        return
    result = data | {"version": 2, "stage": "optimize", "status": "completed"}
    assert send(result).status_code == 422
    result.update(step_id="step", effect="retained", bench_decision="passed")
    assert send(result).json() == {"action": "ack"}
    assert send(result).json() == {"action": "ack"}
    row = call("GET", "/runs/" + rid).json()["data"]["run"]
    assert (
        row["status"] == "completed"
        and row["summary"] == result
        and row["candidate_count"] == 0
    )


def test_production_scope_excludes_ordinary_profiles():
    from agentclaw.community.di.evolution_control_config import EvolutionControlConfig

    image = "registry.test/plugins/ce@sha256:" + "a" * 64
    settings = dict(
        builtin_data_tenant="team", catalog_source="backend",
        smoke_env="prod", smoke_bot="bot", smoke_entity="entity",
        clawevolve_enabled=True, clawevolve_image=image, clawevolve_space="42",
        clawevolve_callback_sha256="b" * 64,
    )
    assert set(EvolutionControlConfig(**settings).approved_profiles()) == {"clawevolve-delegate@1"}
    with pytest.raises(ValueError):
        EvolutionControlConfig(**settings, smoke_strategy_image=image, smoke_evaluator_image=image)
    with pytest.raises(ValueError):
        EvolutionControlConfig(**(settings | {"clawevolve_enabled": False}))
