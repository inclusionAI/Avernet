"""Image publication and execution share a ref, not an in-process strategy registry."""

import json
from pathlib import Path

import pytest

from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.strategy_release import descriptor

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
