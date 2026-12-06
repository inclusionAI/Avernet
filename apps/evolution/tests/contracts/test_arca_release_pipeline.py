"""Exercise the OCB gitlink build contract without a registry, tenant or platform account."""

import json
import os
import runpy
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from avernet_evolution import evaluation_release, strategy_release
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest

APP = Path(__file__).resolve().parents[2]
DEPLOY = APP / "deploy/arca"
PIN = "registry.test/runtime@sha256:" + "a" * 64


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", *args],
        cwd=path,
        text=True,
    ).strip()


def test_prepares_only_committed_inputs_at_gitlink(tmp_path):
    outer = tmp_path / "outer"
    repo = outer / "submodules/avernet"
    app = repo / "apps/evolution"
    app.mkdir(parents=True)
    for directory in ("deploy/arca", "examples"):
        shutil.copytree(APP / directory, app / directory, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "uv.lock", "Dockerfile"):
        shutil.copy(APP / name, app / name)
    for directory in (app / "src", repo / "packages/genome-contracts"):
        directory.mkdir(parents=True)
        (directory / "placeholder").touch()
    for folder in (repo, outer):
        git(folder, "init", "-q")
        git(folder, "add", ".")
        git(folder, "commit", "-qm", "fixture")
    env = dict(os.environ, UV_BASE=PIN, PYTHON_BASE=PIN, ARCA_TERMINAL_BASE=PIN, RSI_ARCA_BASE=PIN)

    def prepare(unit, dest, **overrides):
        return subprocess.run(
            ["bash", DEPLOY / "prepare.sh", unit, dest], check=False, cwd=outer, env=env | overrides
        ).returncode

    for unit in ("agent", "base", "persona-strategy", "persona-evaluator", "meeting-strategy"):
        out = outer / unit
        assert prepare(unit, out) == 0
        dockerfile = (out / "Dockerfile").read_text()
        assert PIN in dockerfile and git(repo, "rev-parse", "HEAD") in dockerfile
        if unit == "agent":
            assert "FROM execution-agent\n" in dockerfile
        elif unit == "base":
            assert "ENTRYPOINT " not in dockerfile and "CMD [" not in dockerfile
        else:
            assert (out / (unit.split("-")[1] + ".json")).is_file()
            assert not (out / "src").exists()
        assert not (out / ".git").exists()
    assert prepare("meeting-evaluator", outer / "bad-data", IFEVAL_INPUT=str(app / "uv.lock")) != 0
    assert prepare("persona-strategy", outer / "floating", RSI_ARCA_BASE="worker:latest") != 0
    (app / "untracked").touch()
    assert prepare("agent", outer / "dirty") != 0
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "ahead")
    assert prepare("agent", outer / "drifted") != 0


@pytest.mark.parametrize("kind", ["strategy", "evaluator"])
def test_publish_only_exact_descriptor(kind):
    if kind == "strategy":
        model, release, directory, route = (
            StrategyImageManifest,
            strategy_release,
            "image-strategies",
            "strategies",
        )
    else:
        model, release, directory, route = (
            evaluation_release.EvaluationImageManifest,
            evaluation_release,
            "image-evaluators",
            "evaluators",
        )
    manifest = model.model_validate_json(
        (APP / "examples" / directory / "persona-heading" / f"{kind}.json").read_bytes()
    )
    record = release.descriptor(manifest, PIN, "a" * 40)
    responses = iter([201, 200, 409])

    def backend(req):
        assert req.method == "POST" and req.url.path.endswith("/v1/" + route)
        assert json.loads(req.content) == record
        return httpx.Response(next(responses))

    publish = runpy.run_path(str(DEPLOY / "register.py"))["publish"]
    with httpx.Client(transport=httpx.MockTransport(backend)) as client:
        for _ in range(2):
            publish(kind, record, client, "https://control.test")
        with pytest.raises(SystemExit, match="409"):
            publish(kind, record, client, "https://control.test")
        with pytest.raises(ValueError):
            publish(kind, record | {"source_commit": "dev"}, client, "https://control.test")
