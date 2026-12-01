"""Consumer-side contract: public registration, isolated execution and Bot-scoped reads."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from avernet_evolution.bootstrap import create_app
from avernet_evolution.core.evolution_run.worker import Worker
from avernet_evolution.core.evolution_strategy.registration import RuntimeKind
from avernet_evolution.core.evolution_strategy.snapshot import COMMAND
from avernet_evolution.local import BOT, build_local_platform
from avernet_evolution.plugins.strategy_releases import (
    DevLane,
    LiveRegistry,
    Releases,
    SnapshotPublisher,
)
from avernet_evolution.plugins.strategy_worker import factory_from_grant

POST = "/openapi/v1/evolution/strategies"
BASE = f"/openapi/v1/bots/{BOT.bot_id}/evolution"
IMAGE = "example/worker@sha256:" + "1" * 64
TOKEN = "r" * 64
AUTHOR = {"Authorization": f"Bearer {TOKEN}"}


class WorkerSandbox:
    async def create(self, spec):
        self.spec = spec
        return spec.worker_id

    async def exec(self, worker_id, command, *, timeout_ms):
        assert command == COMMAND and self.spec.image == IMAGE
        w = Worker(self.channel, {}, worker_id, factory_from_grant=factory_from_grant)
        assert await w.run_once(self.spec.job_token)
        return int(bool(w.last_error))

    async def destroy(self, sandbox_id):
        pass


def test_disabled(settings):
    with TestClient(create_app(settings)) as c:
        assert c.post(POST, json={}, headers=AUTHOR).status_code == 404


async def test_publisher_requires_snapshot_lane(settings, tmp_path):
    from avernet_evolution.composition import compose

    platform = await build_local_platform(settings)
    platform.strategy_publisher = SnapshotPublisher(Releases(tmp_path / "releases"), IMAGE)
    with pytest.raises(ValueError, match="isolated snapshot lane"):
        await compose(settings, platform)


def test_publish_select_run_replay(settings, tmp_path):
    releases = Releases(tmp_path / "releases")
    sandbox = WorkerSandbox()
    settings = settings.model_copy(update={"registration_token": SecretStr(TOKEN)})

    async def platform_factory(s):
        platform = await build_local_platform(s)
        registry = LiveRegistry(releases)
        for record in await platform.registry.list():
            await registry.register(
                replace(
                    record.registration,
                    runtime=replace(
                        record.registration.runtime, kind=RuntimeKind.JOB_WORKER, image=IMAGE, package=None
                    ),
                ),
                {},
            )
        return replace(
            platform,
            registry=registry,
            sandbox=sandbox,
            worker_image=IMAGE,
            strategy_publisher=SnapshotPublisher(releases, IMAGE),
            snapshot_lane=DevLane(releases, sandbox),
        )

    app = create_app(settings, platform_factory=platform_factory)
    with TestClient(app) as c:
        sandbox.channel = app.state.runtime.channel
        bot = {"Authorization": "Bearer " + settings.local_token_file.read_text()}
        params = {"entity_id": BOT.owner_id}
        assert c.post(POST, json={}, headers=bot).status_code == 401
        assert c.get(BASE + "/strategies", headers=AUTHOR, params=params).status_code == 403
        assert c.post(POST, content=b"{}", headers=AUTHOR).status_code == 415
        assert (
            c.post(
                POST,
                content=b" " * 131073,
                headers=AUTHOR | {"Content-Type": "application/json"},
            ).status_code
            == 413
        )
        for invalid in (
            {},
            [],
            {"manifest": {}, "source": "", "entrypoint": "a:B"},
            {"manifest": {}, "entrypoint": "bad;cmd"},
        ):
            assert c.post(POST, json=invalid, headers=AUTHOR).status_code == 422
        assert releases.refs() == []
        # Two independently selectable implementations preinstalled in this worker's Python environment.
        # Use deterministic read-only fixtures; this test does not promote or apply candidates.
        for i, impl in enumerate(
            (
                {"entrypoint": __name__ + ":SkillProbe"},
                {"entrypoint": __name__ + ":PersonaProbe"},
                {"source": f"from {__name__} import PersonaProbe\nclass Strategy(PersonaProbe):\n    pass\n"},
            )
        ):
            bundle = {"manifest": {"sdk": 1, "id": f"dev/probe-{i}"}, **impl}
            r = c.post(POST, json=bundle, headers=AUTHOR)
            assert r.status_code == 200, r.text
            ref = r.json()["data"]["strategy_ref"]
            assert c.post(POST, json=bundle, headers=AUTHOR).json()["data"]["strategy_ref"] == ref
            catalog = c.get(BASE + "/strategies", headers=bot, params=params).json()["data"]["strategies"]
            assert ref in {f"{r['id']}@{r['version']}" for r in catalog}
            binding = {
                "id": "probe",
                "strategy": ref,
                "trigger": {"manual": True},
                "parent": "active",
                "allowed_genes": ["persona"],
                "verification_profile": "rules-file@1",
                "budget": {"max_usd": 0.1, "max_wall_clock_s": 60},
            }
            tag = c.get(BASE + "/bindings", headers=bot, params=params).headers["etag"]
            assert (
                c.put(
                    BASE + "/bindings",
                    json={"bindings": [binding]},
                    headers=bot | {"If-Match": tag},
                    params=params,
                ).status_code
                == 200
            )
            submitted = c.post(
                BASE + "/runs",
                json={"binding_id": "probe"},
                headers=bot | {"Idempotency-Key": f"probe-{i}"},
                params=params,
            )
            assert submitted.status_code == 202, submitted.text
            assert c.portal.call(app.state.runtime.runner.tick) == 1
            run = c.get(
                BASE + "/runs/" + submitted.json()["data"]["run"],
                headers=bot,
                params=params,
            ).json()["data"]["run"]
            assert run["status"] == "completed" and run["strategy"] == ref, run
            assert ("skill-probe" if i == 0 else "persona-probe") in str(run["summary"])


class SkillProbe:
    async def run(self, ctx):
        from avernet_evolution.core.evolution_strategy.models import RunSummary

        return RunSummary(summary="skill-probe")


class PersonaProbe:
    async def run(self, ctx):
        from avernet_evolution.core.evolution_strategy.models import RunSummary

        return RunSummary(summary="persona-probe")
