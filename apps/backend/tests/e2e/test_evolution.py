"""RSI cold start and queued-run contracts on the real Backend service API."""

from dataclasses import replace
from pathlib import Path

import pytest
from avernet_e2e.marker import e2e_case
from avernet_evolution.core.evolution_strategy.image_manifest import (
    StrategyImageManifest,
)
from avernet_evolution.strategy_release import descriptor

from agentclaw.community.core.repository.protocols.bot import BotRepository
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.env_utils import get_current_env
from tests.community.factories.evolution_release import (
    AUTH,
    EVAL_AUTH,
    EVAL_PUBLISH,
    PUBLISH,
    configure_publisher,
    evaluator_release,
)


@pytest.fixture
def local_bot(world, signed_api, e2e_recorder, projection_snapshot):
    call, owner = signed_api
    bot = "rsi-" + e2e_recorder.case_run_id
    path = "/openapi/v1/bots/" + bot
    device = "local_dev_" + bot
    projection_snapshot(bot, lambda: call("GET", path + "/genome/refs", 404))
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        binding_id = world.get(DeviceBindingRepository).insert_binding(
            entity_id=owner,
            entity_type="staff",
            device_id=device,
            device_provider="local",
            env=get_current_env(),
            device_props={},
            status="ACTIVE",
            apply_reason="RSI fixture",
            applied_by=owner,
        )
        world.get(BotRepository).insert(
            dict(
                bot_id=bot,
                bot_name=bot,
                owner_id=owner,
                owner_name=owner,
                bot_type="personal",
                status="ACTIVE",
                entity_id=owner,
                entity_type="staff",
                creator_id=owner,
                active_engine="openclaw",
                device_id=device,
                binding_id=binding_id,
            )
        )
    call(
        "PUT",
        path + "/identity/SOUL",
        body={"content": "# Soul\n\n## Notes\nKeep me.\n"},
    )
    return path


@pytest.fixture
def rsi_bot(local_bot, signed_api, world, backend_client):
    _, owner = signed_api
    image = "registry.test/plugins/heading@sha256:" + "4" * 64
    manifest = (
        Path(__file__).resolve().parents[3]
        / "evolution/examples/image-strategies/persona-heading/strategy.json"
    )
    strategy = descriptor(
        StrategyImageManifest.model_validate_json(manifest.read_bytes()),
        image,
        "a" * 40,
    )
    evaluator = evaluator_release()
    configure_publisher(world)
    world.injector.binder.bind(
        EvolutionControlConfig,
        to=replace(
            world.get(EvolutionControlConfig),
            builtin_data_tenant=DEFAULT_AVERNET_TENANT,
            smoke_env=get_current_env(),
            smoke_entity=owner,
            smoke_bot=local_bot.rsplit("/", 1)[1],
            smoke_strategy_image=image,
            smoke_evaluator_image=evaluator["registration"]["runtime"]["image"],
        ),
    )
    for path, auth, release in (
        (PUBLISH, AUTH, strategy),
        (EVAL_PUBLISH, EVAL_AUTH, evaluator),
    ):
        response = backend_client.post(path, headers=auth, json=release)
        assert response.status_code == 201, response.text
    return local_bot


@e2e_case(
    id="BACKEND-RSI-001",
    suite="backend-evolution",
    layer="service-api",
    state="ready",
    covers=[
        "POST /openapi/v1/bots/{bot_id}/genome/baseline:initialize",
        "GET /openapi/v1/bots/{bot_id}/genome/drift",
    ],
    summary="Initialize Active once, then detect live persona drift without moving Active",
)
def test_baseline_and_drift(local_bot, signed_api, resource_registry, e2e_recorder):
    call, _ = signed_api
    genome = local_bot + "/genome"
    initialize = genome + "/baseline:initialize"
    baseline = call("POST", initialize, 201)
    parent = baseline["revision"]
    e2e_recorder.expect("first capture creates Active", baseline["created"], True)
    e2e_recorder.expect(
        "initially in sync", call("GET", genome + "/drift"), {"drift": None}
    )
    call(
        "PUT",
        local_bot + "/identity/SOUL",
        body={"content": "# Updated live persona\n"},
    )
    drift = call("GET", genome + "/drift")["drift"]
    e2e_recorder.expect(
        "drift relative to original Active",
        (drift["active"], drift["observed"] != parent),
        (parent, True),
    )
    e2e_recorder.expect(
        "retry preserves Active",
        call("POST", initialize),
        {"created": False, "revision": parent},
    )


@e2e_case(
    id="BACKEND-RSI-002",
    suite="backend-evolution",
    layer="service-api",
    state="ready",
    covers=[
        "GET /openapi/v1/bots/{bot_id}/evolution/strategies",
        "GET /openapi/v1/bots/{bot_id}/evolution/evaluators",
        "GET /openapi/v1/bots/{bot_id}/evolution/bindings",
        "PUT /openapi/v1/bots/{bot_id}/evolution/bindings",
        "POST /openapi/v1/bots/{bot_id}/evolution/runs",
        "GET /openapi/v1/bots/{bot_id}/evolution/runs",
        "GET /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}",
        "POST /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}:cancel",
        "POST /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/review",
        "GET /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/candidates",
        "GET /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/evidence",
        "GET /openapi/v1/bots/{bot_id}/evolution/runs/{run_id}/strategy-output",
    ],
    summary="Pin registered plugins, submit once across retries, cancel before dispatch and reject approval without a candidate",
)
def test_cancel_before_dispatch(rsi_bot, signed_api, resource_registry, e2e_recorder):
    call, _ = signed_api
    evolution = rsi_bot + "/evolution"
    bindings, runs = evolution + "/bindings", evolution + "/runs"
    strategy, evaluator = (
        "examples/add-persona-heading@1.0.0",
        "examples/persona-heading@1.0.0",
    )
    for kind, ref in [("strategies", strategy), ("evaluators", evaluator)]:
        rows = call("GET", evolution + "/" + kind)[kind]
        assert ref in [row["id"] + "@" + row["version"] for row in rows]
    binding = dict(
        id="smoke",
        strategy=strategy,
        evaluator=evaluator,
        verification_profile="persona-heading-smoke@1",
        budget=dict(max_usd=0, max_wall_clock_s=600),
        allowed_genes=["persona/SOUL.md"],
    )
    initial = call("GET", bindings, raw=True).headers["etag"]
    saved = call(
        "PUT",
        bindings,
        headers={"If-Match": initial},
        body={"bindings": [binding]},
        raw=True,
    )
    assert call("GET", bindings)["bindings"][0]["id"] == binding["id"]
    assert saved.headers["etag"] != initial

    def submit(status):
        return call(
            "POST",
            runs,
            status,
            headers={"Idempotency-Key": "first-run"},
            body={"binding_id": binding["id"]},
            raw=True,
        ).json()

    e2e_recorder.expect(
        "submission needs Active", submit(409)["error"]["code"], "no_genome_baseline"
    )
    parent = call("POST", rsi_bot + "/genome/baseline:initialize", 201)["revision"]
    run_id = submit(202)["data"]["run"]
    e2e_recorder.expect(
        "retry returns the same run", submit(202)["data"]["run"], run_id
    )
    path = runs + "/" + run_id
    queued = call("GET", path)["run"]
    assert [r["id"] for r in call("GET", runs)["runs"]] == [run_id]
    assert (
        queued["status"],
        queued["parent_revision"],
        queued["strategy"],
        queued["evaluator"],
    ) == ("queued", parent, strategy, evaluator)
    assert call("GET", path + "/candidates")["candidates"] == []
    assert call("GET", path + "/evidence") == {
        "events": [],
        "jobs": [],
        "next_cursor": 0,
    }
    output = call("GET", path + "/strategy-output", raw=True)
    assert (
        output.headers["Cache-Control"] == "no-store"
        and output.json()["data"]["output"] is None
    )
    cancelled = call("POST", path + ":cancel", body={})["run"]
    e2e_recorder.expect(
        "cancel before dispatch",
        (cancelled["status"], cancelled["end_reason"]),
        ("cancelled", "operator_cancelled"),
    )
    call(
        "POST",
        path + "/review",
        409,
        body={
            "decision": "approve",
            "reason": "Review cancelled run",
            "revision": "sha256:" + "0" * 64,
            "expected_parent": parent,
        },
    )
    e2e_recorder.expect(
        "ineligible approval not recorded", call("GET", path)["run"]["review"], None
    )
    assert call("POST", rsi_bot + "/genome/baseline:initialize")["revision"] == parent
