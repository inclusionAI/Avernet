"""Draft ownership: immutable pair selection, conditional edits and no legacy execution."""

import asyncio
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from agentclaw.community.api.evolution_binding_service import BindingPreconditionFailed
from agentclaw.community.core.repository.implementations.evolution import (
    EvolutionBindingRepository,
)
from agentclaw.community.core.repository.protocols.evolution import (
    EvolutionBindingRepositoryProtocol,
)
from agentclaw.community.di.evolution_control_config import (
    EvolutionControlClientFactory,
)
from agentclaw.community.plugins.community.database import CommunityDatabase
from agentclaw.community.utils.avernet_tenant import DEFAULT_AVERNET_TENANT
from agentclaw.community.utils.env_utils import get_current_env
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

URL = f"/openapi/v1/bots/{BOT}/evolution/bindings?entity_id={ENTITY}&user_id={OWNER}"


def test_choose_published_pair_with_optimistic_lock(world, app_with_testing_modules):
    seed_control(world)
    configure_publisher(world)
    client = TestClient(app_with_testing_modules)
    strategy, evaluator = release(), evaluator_release()
    assert client.post(PUBLISH, headers=AUTH, json=strategy).status_code == 201
    assert (
        client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=evaluator).status_code == 201
    )
    draft = dict(
        id="nightly",
        strategy="examples/hello@1.0.0",
        evaluator="examples/persona-heading@1.0.0",
        verification_profile="behavior-quality@1",
        allowed_genes=["persona"],
        budget={"max_usd": 1, "max_wall_clock_s": 60},
    )
    auth = headers()
    del auth["If-Match"]

    def save(tag, *entries):
        return client.put(
            URL,
            headers=auth if tag is None else auth | {"If-Match": tag},
            json={"bindings": entries},
        )

    first = client.get(URL, headers=auth)
    assert first.json()["data"] == {"bindings": [], "etag": "", "state": "draft"}
    empty = first.headers["etag"]
    assert empty == '""'
    assert save(None, draft).status_code == 428
    assert save("*", draft).status_code == 412
    saved = save(empty, draft)
    assert saved.status_code == 200, saved.text
    tag = saved.headers["etag"]
    assert tag != empty and "sha256:" not in saved.text and '"pins"' not in saved.text
    assert save(empty, draft).status_code == 412
    for entries in [
        (draft, draft),
        (draft | {"evaluator": "examples/persona-heading@latest"},),
        (draft | {"image": "somewhere"},),
        (draft | {"trigger": {"manual": False}},),
    ]:
        assert save(tag, *entries).status_code == 422
    assert client.get(URL, headers=auth).headers["etag"] == tag
    repo = world.get(EvolutionBindingRepositoryProtocol)
    scope = (get_current_env(), DEFAULT_AVERNET_TENANT, ENTITY, BOT)
    assert repo.get(*scope)["pins"] == {
        draft["id"]: {
            k: {"ref": draft[k], "image": obj["registration"]["runtime"]["image"]}
            for k, obj in [("strategy", strategy), ("evaluator", evaluator)]
        }
    }
    for i in range(4):
        assert repo.get(*(scope[:i] + ("different",) + scope[i + 1 :])) is None
    evaluator["registration"]["version"] = "2.0.0"
    evaluator["registration"]["runtime"]["image"] = evaluator["registration"][
        "runtime"
    ]["image"].replace("f" * 64, "e" * 64)
    assert (
        client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=evaluator).status_code == 201
    )
    assert repo.get(*scope)["pins"]["nightly"]["evaluator"]["ref"] == draft["evaluator"]
    updated = save(tag, draft | {"evaluator": "examples/persona-heading@2.0.0"})
    assert updated.status_code == 200 and updated.headers["etag"] != tag
    assert (
        repo.get(*scope)["pins"]["nightly"]["evaluator"]["image"]
        == evaluator["registration"]["runtime"]["image"]
    )
    assert save(tag).status_code == 412
    assert (
        client.post(
            URL.replace("bindings?", "runs?"),
            headers=headers(),
            json={"binding_id": "nightly"},
        ).status_code
        == 503
    )
    assert client.get(URL, headers=AUTH).status_code == 401
    assert not world.get(EvolutionControlClientFactory).calls


def test_concurrent_create_and_edit_persist_across_reopen(tmp_path):
    url = f"sqlite:///{tmp_path / 'drafts.sqlite'}"
    asyncio.run(CommunityDatabase(url).bootstrap())
    scope = ("env", "tenant", "entity", "bot")

    def repo():
        return EvolutionBindingRepository(CommunityDatabase(url))

    def race(tag):
        def write(value):
            try:
                return repo().replace(*scope, "actor", tag, {"value": value})
            except BindingPreconditionFailed:
                return None

        with ThreadPoolExecutor(4) as pool:
            tags = list(pool.map(write, range(4)))
        winners = [t for t in tags if t is not None]
        assert len(winners) == 1
        assert repo().get(*scope) == {
            "value": tags.index(winners[0]),
            "etag": winners[0],
        }
        return winners[0]

    first = race("")
    assert race(first) != first
