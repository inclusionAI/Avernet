"""SDK 1 publisher scope and canonical artifact for Backend HTTP contracts."""

import hashlib
from pathlib import Path

from avernet_evolution import evaluation_release
from avernet_evolution.core.evolution_strategy.image_manifest import (
    StrategyImageManifest,
)
from avernet_evolution.strategy_release import descriptor

from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT

EVAL_PUBLISH = "/api/internal/evolution-publisher/v1/evaluators"
EVAL_TOKEN = "evaluator-ci-fixture-not-a-production-secret"
EVAL_AUTH = {"Authorization": "Bearer " + EVAL_TOKEN}

PUBLISH = "/api/internal/evolution-publisher/v1/strategies"
TOKEN = "ci-fixture-only-not-a-production-secret"
AUTH = {"Authorization": "Bearer " + TOKEN}


def release():
    path = (
        Path(__file__).resolve().parents[4]
        / "evolution/examples/image-strategies/hello/strategy.json"
    )
    return descriptor(
        StrategyImageManifest.model_validate_json(path.read_bytes()),
        "registry.test/plugins/hello@sha256:" + "a" * 64,
        "b" * 40,
    )


def evaluator_release():
    path = (
        Path(__file__).resolve().parents[4]
        / "evolution/examples/image-evaluators/persona-heading/evaluator.json"
    )
    return evaluation_release.descriptor(
        evaluation_release.EvaluationImageManifest.model_validate_json(
            path.read_bytes()
        ),
        "registry.test/evaluators/persona-heading@sha256:" + "f" * 64,
        "c" * 40,
    )


def configure_publisher(world):
    world.injector.binder.bind(
        EvolutionControlConfig,
        to=EvolutionControlConfig(
            catalog_source="backend",
            upstream="http://legacy.test",
            evaluator_publisher_token_sha256=hashlib.sha256(
                EVAL_TOKEN.encode()
            ).hexdigest(),
            evaluator_publisher_tenant=DEFAULT_AVERNET_TENANT,
            evaluator_publisher_namespace="examples",
            evaluator_publisher_image_prefix="registry.test/evaluators",
            publisher_namespace="examples",
            publisher_tenant=DEFAULT_AVERNET_TENANT,
            publisher_image_prefix="registry.test/plugins",
            publisher_token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),
        ),
    )
