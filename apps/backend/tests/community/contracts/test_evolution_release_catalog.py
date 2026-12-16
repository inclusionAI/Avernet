"""Real Backend app + database, no Evolution server, author imports or sandbox."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace

import pytest

from fastapi.testclient import TestClient

from agentclaw.community.api.evolution_catalog_service import (
    EvolutionCatalogServiceProtocol,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionReleaseRepositoryProtocol,
)
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT
from tests.community.factories.evolution_control import (
    BOT,
    ENTITY,
    OWNER,
    headers,
    seed_control,
)
from tests.community.factories.evolution_release import (
    AUTH,
    PUBLISH,
    configure_publisher,
    release,
)

CATALOG = (
    f"/openapi/v1/bots/{BOT}/evolution/strategies?entity_id={ENTITY}&user_id={OWNER}"
)


def test_publish_and_read_without_upstream(world, app_with_testing_modules):
    client = TestClient(app_with_testing_modules)
    data = release()
    assert client.post(PUBLISH, headers=AUTH, json=data).status_code == 404
    seed_control(world)
    configure_publisher(world)
    assert client.post(PUBLISH, headers=headers(), json=data).status_code == 401
    assert client.post(PUBLISH, headers=AUTH, json=data).status_code == 201
    assert client.post(PUBLISH, headers=AUTH, json=data).status_code == 200
    assert (
        client.post(
            PUBLISH, headers=AUTH, json=data | {"source_commit": "c" * 40}
        ).status_code
        == 409
    )
    assert client.get(CATALOG, headers=AUTH).status_code == 401
    assert (
        client.get(CATALOG.replace(BOT, "unrelated-bot"), headers=headers()).status_code
        == 404
    )
    response = client.get(CATALOG, headers=headers())
    assert response.status_code == 200, response.text
    assert response.json()["data"]["strategies"] == [
        {
            "id": "examples/hello",
            "version": "1.0.0",
            "needs": {},
            "enabled": False,
            "params_schema": data["registration"]["params_schema"],
            "mutation_capability": None,
            "conformance": "pending",
        }
    ]
    assert (
        not world.get(EvolutionCatalogServiceProtocol)
        .list_strategy_releases("another-tenant")
        .strategies
    )
    assert not world.get(EvolutionReleaseRepositoryProtocol).registrations(
        "another-env", DEFAULT_AVERNET_TENANT, "strategy"
    )


def test_rejected_descriptors_never_enter_catalog(world, app_with_testing_modules):
    configure_publisher(world)
    client = TestClient(app_with_testing_modules)
    for key, value, status in [
        ("id", "other/hello", 403),
        ("runtime", {"kind": "in_process"}, 422),
        ("params_schema", {"type": "not-a-type"}, 422),
        (
            "runtime",
            {
                "kind": "job_worker",
                "image": "registry.test/plugins-evil/hello@sha256:" + "c" * 64,
            },
            403,
        ),
    ]:
        bad = deepcopy(release())
        bad["registration"][key] = value
        assert client.post(PUBLISH, headers=AUTH, json=bad).status_code == status
    assert (
        client.post(
            PUBLISH, headers=AUTH, json=release() | {"tenant": "other"}
        ).status_code
        == 422
    )
    assert (
        client.post(PUBLISH, headers=AUTH, json={"oversize": "x" * 33000}).status_code
        == 413
    )
    assert (
        not world.get(EvolutionCatalogServiceProtocol)
        .list_strategy_releases(DEFAULT_AVERNET_TENANT)
        .strategies
    )


def test_racing_publishers_converge_after_reopen(tmp_path):
    import asyncio

    from agentclaw.community.core.repository.implementations.evolution import (
        EvolutionReleaseRepository,
    )
    from agentclaw.community.plugins.community.database import CommunityDatabase

    # Separate connection pools, no process-global in-memory DB or lock.
    url = f"sqlite:///{tmp_path / 'releases.sqlite'}"
    asyncio.run(CommunityDatabase(url).bootstrap())

    def publish(_):
        repo = EvolutionReleaseRepository(CommunityDatabase(url))
        return repo.insert("test", "tenant", release())

    with ThreadPoolExecutor(4) as pool:
        created = list(pool.map(publish, range(4)))
    assert sorted(created) == [False, False, False, True]
    reopened = EvolutionReleaseRepository(CommunityDatabase(url))
    assert reopened.registrations("test", "tenant", "strategy") == [
        release()["registration"]
    ]


def test_independent_plugin_selection_pins_only_scoped_exact_versions(
    world, app_with_testing_modules
):
    import pytest

    from agentclaw.community.api.evolution_catalog_service import ReleaseNotFound
    from tests.community.factories.evolution_release import (
        EVAL_AUTH,
        EVAL_PUBLISH,
        evaluator_release,
    )

    client = TestClient(app_with_testing_modules)
    seed_control(world)
    catalog_url = CATALOG.replace("/strategies?", "/evaluators?")
    assert client.get(catalog_url, headers=headers()).status_code == 503
    configure_publisher(world)
    method = evaluator_release()
    # Identical id@version in two different plugin kinds does not alias.
    method["registration"]["id"] = "examples/hello"
    ref = "examples/hello@1.0.0"
    tenant = DEFAULT_AVERNET_TENANT
    svc = world.get(EvolutionCatalogServiceProtocol)
    assert client.post(PUBLISH, headers=AUTH, json=release()).status_code == 201
    with pytest.raises(ReleaseNotFound):
        svc.resolve_pair(tenant, ref, ref)
    assert client.post(EVAL_PUBLISH, headers=AUTH, json=method).status_code == 401
    assert client.post(PUBLISH, headers=EVAL_AUTH, json=release()).status_code == 401
    assert (
        client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=release()).status_code == 422
    )
    assert client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=method).status_code == 201
    assert client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=method).status_code == 200
    pin = svc.resolve_pair(tenant, ref, ref)
    assert pin.strategy.image == release()["registration"]["runtime"]["image"]
    assert pin.evaluator.image == method["registration"]["runtime"]["image"]
    assert client.get(catalog_url, headers=headers()).json()["data"]["evaluators"] == [
        {
            "id": "examples/hello",
            "version": "1.0.0",
            "gene": "persona",
            "enabled": False,
            "conformance": "pending",
        }
    ]
    with pytest.raises(ReleaseNotFound):
        svc.resolve_pair("other", ref, ref)
    updated = deepcopy(method)
    updated["registration"]["runtime"]["image"] = pin.evaluator.image.replace(
        "f" * 64, "d" * 64
    )
    assert client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=updated).status_code == 409
    updated["registration"]["version"] = "1.1.0"
    assert client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=updated).status_code == 201
    assert svc.resolve_pair(tenant, ref, ref) == pin
    assert (
        svc.resolve_pair(tenant, ref, "examples/hello@1.1.0").evaluator.image
        != pin.evaluator.image
    )
    # Publishing alone cannot enable execution.
    assert (
        client.post(
            CATALOG.replace("/strategies?", "/runs?"),
            headers=headers(),
            json={"binding_id": "fixture"},
        ).status_code
        == 503
    )


def test_strategy_publisher_namespaces(world, app_with_testing_modules):
    configure_publisher(world)
    client = TestClient(app_with_testing_modules)
    cfg = world.get(EvolutionControlConfig)
    data = release()
    record = data["registration"]
    record["id"] = "clawevolve/bot-evolution"

    def publish():
        return client.post(PUBLISH, headers=AUTH, json=data).status_code

    assert publish() == 403
    for invalid in ([], ["examples", "*"], ["examples", ""]):
        with pytest.raises(ValueError):
            replace(cfg, publisher_namespace=invalid)
    enabled = replace(cfg, publisher_namespace=["examples", "clawevolve"])
    assert enabled.evaluator_publisher == cfg.evaluator_publisher
    world.injector.binder.bind(EvolutionControlConfig, to=enabled)
    assert publish() == 201
    assert publish() == 200
    assert client.post(PUBLISH, headers=AUTH, json=release()).status_code == 201
    record["id"] = "claw/other"
    assert publish() == 403
    record["id"] = "clawevolve/bot-evolution"
    record["runtime"]["image"] = "other.test/plugins/ce@sha256:" + "a" * 64
    assert publish() == 403
