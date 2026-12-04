"""Image publication and execution share a ref, not an in-process strategy registry."""

import json
import sys
from pathlib import Path

import httpx
import pytest

from avernet_evolution.adapters.jobs import build_job_app
from avernet_evolution.core.evolution_run.worker import Worker
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.plugins import entrypoint
from avernet_evolution.plugins.job_http import HttpWorkerTransport
from avernet_evolution.strategy_release import descriptor

from .worker_fixture import RUN_ID, TOKENS, seed_channel

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/image-strategies/hello"
DATA = json.loads((EXAMPLE / "strategy.json").read_text())
IMAGE = "registry.example.test/plugins/hello@sha256:" + "a" * 64
COMMIT = "b" * 40


def test_ci_descriptor_never_imports_author_code():
    manifest = StrategyImageManifest(**(DATA | {"entrypoint": "not_installed:Strategy"}))
    release = descriptor(manifest, IMAGE, COMMIT)
    assert release == {
        "kind": "strategy",
        "sdk": 1,
        "source_commit": COMMIT,
        "entrypoint": "not_installed:Strategy",
        "registration": {
            "id": DATA["id"],
            "version": DATA["version"],
            "needs": {},
            "params_schema": DATA["params_schema"],
            "runtime": {"kind": "job_worker", "image": IMAGE},
        },
    }


@pytest.mark.parametrize(
    "changes,image,commit",
    [
        ({"sdk": True}, IMAGE, COMMIT),
        ({"sdk": 2}, IMAGE, COMMIT),
        ({"id": "dev/foo"}, IMAGE, COMMIT),
        ({"entrypoint": "module:call()"}, IMAGE, COMMIT),
        ({"version": "latest"}, IMAGE, COMMIT),
        ({"runtime": {"kind": "in_process"}}, IMAGE, COMMIT),
        ({}, "registry.example/hello:latest", COMMIT),
        ({}, "registry.example/hello@sha256:abcd", COMMIT),
        ({}, IMAGE.replace("registry.example.test", "registry:latest"), COMMIT),
        ({}, IMAGE.replace("/hello@", "/hello:latest@"), COMMIT),
        ({}, IMAGE, "abc"),
        ({"needs": {"agents@1": {"definitions": []}}}, IMAGE, COMMIT),
        ({"needs": {"models@1": {"bad": True}}}, IMAGE, COMMIT),
        ({"needs": {"made-up@1": {}}}, IMAGE, COMMIT),
        ({"params_schema": {"$ref": "other.json"}}, IMAGE, COMMIT),
        ({"mutation_capability": []}, IMAGE, COMMIT),
    ],
)
def test_invalid_releases_fail_closed(changes, image, commit):
    with pytest.raises(ValueError):
        descriptor(StrategyImageManifest(**(DATA | changes)), image, commit)


def test_image_entrypoint_refuses_ambiguous_image(monkeypatch):
    monkeypatch.setenv("EVOLUTION_STRATEGY_MANIFEST", str(EXAMPLE / "strategy.json"))
    monkeypatch.setenv(entrypoint.ENV_STRATEGIES, "other/strategy@1.0.0=another:Class")
    with pytest.raises(ValueError, match="either"):
        entrypoint.main_from_env()
    monkeypatch.delenv(entrypoint.ENV_STRATEGIES)
    monkeypatch.setattr(entrypoint, "main", lambda strategies, *, single_job: (list(strategies), single_job))
    assert entrypoint.main_from_env() == (["examples/hello@1.0.0"], True)


async def test_image_worker_claims_exact_ref_then_loads_example(monkeypatch):
    channel = seed_channel(queued=True)
    transport = httpx.ASGITransport(app=build_job_app(channel))
    monkeypatch.syspath_prepend(str(EXAMPLE))
    monkeypatch.delitem(sys.modules, "hello_strategy", raising=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://worker.test") as client:
        http = HttpWorkerTransport("http://worker.test", client=client)

        worker_id = "fixture-image"

        def worker(strategy_id):
            manifest = StrategyImageManifest(**(DATA | {"id": strategy_id}))
            return Worker(http, entrypoint.image_strategy(manifest), worker_id)

        token = TOKENS.issue(worker_id)
        assert not await worker("examples/hello").run_once(token)
        assert "hello_strategy" not in sys.modules
        correct = worker("test/worker")
        assert await correct.run_once(token)
        assert correct.last_error is None
        run = channel.store.get_run(RUN_ID)
        assert run.status.value == "completed"
        assert run.summary["summary"] == f"Hello from strategy run {RUN_ID}"


async def test_image_worker_does_not_complete_invalid_result(monkeypatch, tmp_path):
    (tmp_path / "bad_result.py").write_text("class Plugin:\n    async def run(self, ctx): return None\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    channel = seed_channel(queued=True)
    manifest = StrategyImageManifest(**(DATA | {"id": "test/worker", "entrypoint": "bad_result:Plugin"}))
    transport = httpx.ASGITransport(app=build_job_app(channel))
    async with httpx.AsyncClient(transport=transport, base_url="http://worker.test") as client:
        worker = Worker(
            HttpWorkerTransport("http://worker.test", client=client),
            entrypoint.image_strategy(manifest),
            "fixture-image",
        )
        assert await worker.run_once(TOKENS.issue("fixture-image"))
        assert "must return RunSummary" in worker.last_error
        assert channel.store.get_run(RUN_ID).status.value != "completed"
