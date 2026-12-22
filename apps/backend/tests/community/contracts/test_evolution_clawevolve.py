"""Real HTTP, binding CAS and SQL lifecycle; replace only external task I/O and Genome read."""

import asyncio
import hashlib
import hmac
import json
from secrets import token_hex
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agentclaw.community.api.evolution_run_service import EvolutionRunServiceProtocol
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
    delegated_policy,
    headers,
    seed_control,
)
from tests.community.factories.evolution_release import (
    AUTH,
    PUBLISH,
    TOKEN,
    StrategyImageManifest,
    descriptor,
)


@pytest.mark.parametrize(
    "scenario",
    [
        "complete",
        "extra_bot",
        "cancel",
        "wrong_receipt",
        "other",
        "wrong_image",
        "missing_space",
        "unpublished",
    ],
)
def test_native(world, app_with_testing_modules, monkeypatch, scenario):
    seed_control(world, space_id=None if scenario == "missing_space" else 42)
    token = token_hex(32)
    image = "registry.test/plugins/ce@sha256:" + "a" * 64
    from dataclasses import replace

    policy = delegated_policy(hashlib.sha256(token.encode()).digest())
    if scenario == "other":
        policy = replace(
            policy,
            strategy="examples/external",
            evaluator="examples/check@1.0.0",
            profile="external@1",
            genes=("persona/IDENTITY.md",),
            max_seconds=600,
        )
    name, version = policy.strategy, "3.0.0"
    config = EvolutionControlConfig(
        publisher_token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),
        publisher_tenant=DEFAULT_AVERNET_TENANT,
        publisher_namespace=name.split("/")[0],
        publisher_image_prefix="registry.test/plugins",
        delegation=policy,
        catalog_source="backend",
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=get_current_env(),
        smoke_bot=BOT,
        smoke_entity=ENTITY,
    )
    if scenario == "extra_bot":
        config = replace(
            config, smoke_entity="", smoke_bot="", allow_all_bots_in_smoke_env=True,
            smoke_bots=[
                {"smoke_entity": "origin", "smoke_bot": "original"},
                {"smoke_entity": ENTITY, "smoke_bot": BOT},
            ],
        )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    client = TestClient(app_with_testing_modules)

    manifest = StrategyImageManifest(
        sdk=1,
        id=name,
        version=version,
        entrypoint="strategy:Strategy",
        params_schema={
            "type": "object",
            "properties": {
                "goal": {"type": "string", "minLength": 1},
                "max_rounds": {"const": 1},
            },
            "required": ["goal"],
            "additionalProperties": False,
        },
    )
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

    older = manifest.model_copy(update={"version": "2.1.2"})
    old_image = image[:-1] + "d"
    assert client.post(
        PUBLISH, headers=AUTH, json=descriptor(older, old_image, "c" * 40)
    ).status_code == 201
    items = call("GET", "/strategies").json()["data"]["strategies"]
    assert {f"{item['id']}@{item['version']}" for item in items if item["enabled"]} == {
        manifest.ref, older.ref,
    }
    assert not call("GET", "/evaluators").json()["data"]["evaluators"]
    binding = dict(
        id="ce",
        strategy=manifest.ref,
        evaluator=policy.evaluator,
        verification_profile=policy.profile,
        allowed_genes=list(policy.genes),
        budget=dict(max_usd=0, max_wall_clock_s=policy.max_seconds),
        params={"goal": "hello", "max_rounds": 1},
    )
    for bad in (
        {"budget": dict(max_usd=0, max_wall_clock_s=policy.max_seconds + 1)},
        {"allowed_genes": ["persona/OTHER.md"]},
        {"verification_profile": "eval-only/test"},
        {"params": {}},
        {"params": {"goal": " "}},
        {"params": {"goal": "hello", "max_rounds": 1.0}},
        {"params": {"goal": "hello", "operator": "other"}},
        {"params": {"goal": "hello", "max_rounds": 2}},
        {"evaluator": "other@1"},
        {"strategy": f"{name}-other@{version}"},
        {"strategy": f"{name}@9.9.9"},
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
            *scope,
            OWNER,
            draft["etag"],
            {"bindings": draft["bindings"], "pins": draft["pins"]},
        )
    service = world.get(EvolutionRunServiceProtocol)
    monkeypatch.setattr(
        service.registry,
        "get_revision",
        lambda *_: SimpleNamespace(revision=SimpleNamespace(id="parent")),
    )

    def submit():
        return call("POST", "/runs", json={"binding_id": "ce"}).json()["data"]["run"]

    if scenario in ("wrong_image", "missing_space"):
        if scenario == "wrong_image":
            draft["pins"]["ce"]["strategy"]["image"] = image[:-1] + "c"
            repo.replace(
                *scope,
                OWNER,
                draft["etag"],
                {"bindings": draft["bindings"], "pins": draft["pins"]},
            )
        assert call("POST", "/runs", json={"binding_id": "ce"}).status_code == 422
        return
    rid = submit()
    assert submit() == rid

    endpoint = "/api/internal/evolution/v1/runs/" + rid + "/external-events"

    def send(event):
        raw = json.dumps(event).encode()
        signature = hmac.digest(
            policy.callback_key, rid.encode() + b"\n" + raw, "sha256"
        ).hex()
        return client.post(endpoint, content=raw, headers={"X-RSI-Callback": signature})

    class Provider:
        def delegated_task_id(self, job):
            assert job["space"] == "42"
            assert job["ref"] == manifest.ref
            assert job["params"] == binding["params"]
            assert "task_id" not in job
            return "opaque-task"

        def execute(self, claim):
            self.job = claim["job"]
            early = dict(task_id="other", version=1, status="running", stage="plan")
            self.early = send(early).json()
            return {
                "sandbox": "local",
                "result": {
                    "kind": "delegated",
                    "task_id": "wrong"
                    if scenario == "wrong_receipt"
                    else self.job["task_id"],
                },
            }

    provider = Provider()
    dispatcher = world.get(EvolutionDispatcher)
    if scenario == "unpublished":
        monkeypatch.setattr(service.releases, "lookup", lambda *_: None)
        assert asyncio.run(dispatcher.dispatch_once(provider))
        assert not hasattr(provider, "job")
        assert call("GET", "/runs/" + rid).json()["data"]["run"]["status"] == "failed"
        return
    assert asyncio.run(dispatcher.dispatch_once(provider))
    assert not asyncio.run(dispatcher.dispatch_once(provider))
    if scenario == "wrong_receipt":
        assert call("GET", "/runs/" + rid).json()["data"]["run"]["status"] == "failed"
        return
    assert provider.early == {"action": "wait"}
    data = {
        "task_id": provider.job["task_id"],
        "version": 1,
        "status": "running",
        "stage": "plan",
    }
    assert client.post(endpoint, json=data).status_code == 401
    raw = json.dumps(data).encode()
    for message in (b"wrong-run\n" + raw, rid.encode() + b"\n" + raw + b" "):
        signature = hmac.digest(policy.callback_key, message, "sha256").hex()
        assert (
            client.post(
                endpoint, content=raw, headers={"X-RSI-Callback": signature}
            ).status_code
            == 401
        )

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
        builtin_data_tenant="team",
        catalog_source="backend",
        smoke_env="prod",
        smoke_bot="bot",
        smoke_entity="entity",
        delegation=delegated_policy(b"b" * 32),
    )
    assert EvolutionControlConfig(**settings).delegation == settings["delegation"]
    with pytest.raises(ValueError):
        EvolutionControlConfig(
            **settings, smoke_strategy_image=image, smoke_evaluator_image=image
        )
    with pytest.raises(ValueError):
        EvolutionControlConfig(**(settings | {"delegation": None}))


def test_extra_delegated_bot_scope():
    from dataclasses import replace

    config = EvolutionControlConfig(
        builtin_data_tenant="team",
        catalog_source="backend",
        smoke_env="pre",
        allow_all_bots_in_smoke_env=True,
        smoke_bots=[
            {"smoke_entity": "origin", "smoke_bot": "original"},
            {"smoke_entity": "entity", "smoke_bot": "one"},
            {"smoke_entity": "entity", "smoke_bot": "two"},
        ],
        delegation=delegated_policy(b"b" * 32),
    )
    original = SimpleNamespace(bot_id="original", entity_id="origin", current_owner_id="first")
    assert config.native_allowed("pre", "team", original, "first")
    for bot_id in ("one", "two"):
        bot = SimpleNamespace(bot_id=bot_id, entity_id="entity", current_owner_id="extra")
        assert config.native_allowed("pre", "team", bot, "extra")
        assert not config.native_allowed("pre", "other", bot, "extra")
        assert not config.native_allowed("prod", "team", bot, "extra")
        bot.current_owner_id = "another"
        assert not config.native_allowed("pre", "team", bot, "extra")
    for entity, bot_id in (("entity", "third"), ("other", "one"), ("origin", "two")):
        bot = SimpleNamespace(bot_id=bot_id, entity_id=entity, current_owner_id="extra")
        assert not config.native_allowed("pre", "team", bot, "extra")
    with pytest.raises(ValueError):
        replace(config, smoke_env="prod", allow_all_bots_in_smoke_env=False)
    with pytest.raises(ValueError):
        replace(config, smoke_bots=[{"smoke_bot": "one"}])
    with pytest.raises(ValueError):
        replace(config, smoke_entity="origin", smoke_bot="original")
