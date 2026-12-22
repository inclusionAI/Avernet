"""Two image contracts, real HTTP ingress, SQL journal and candidate-only Genome registry."""

import asyncio
import base64
import json
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from agentclaw.community.di.evolution_dispatch import EvolutionDispatcher

import pytest
from agentclaw.community.api.bot_genome_registry_service import GenomeRegistryProtocol
from agentclaw.community.core.repository.protocols.bot import (
    GenomeRefRepositoryProtocol,
)
from agentclaw.community.core.repository.protocols.devices import (
    DeviceBindingRepository,
)
from agentclaw.community.core.services.identity import IdentityService
from agentclaw.community.di.evolution_control_config import EvolutionControlConfig
from agentclaw.community.utils.avernet_tenant import (
    DEFAULT_AVERNET_TENANT,
    avernet_tenant_scope,
)
from agentclaw.community.utils.env_utils import get_current_env
from avernet_evolution.core.evolution_strategy.image_manifest import (
    StrategyImageManifest,
)
from avernet_evolution import evaluation_release
from avernet_evolution.smoke_profiles import CASES, MEETING, SKILL
from avernet_evolution.plugins.meeting_probe import continuation
from avernet_evolution.evaluation_wire import EvaluationInput
from avernet_genome.patch_models import GenomePatch
from agentclaw.community.core.bot_genome.models import RevisionStatus
from avernet_evolution.strategy_release import descriptor
from agentclaw.community.core.bot_genome.models import BotRef, Provenance, ProvenanceKind
from fastapi.testclient import TestClient

from tests.community._flows.evolution.api_lifecycle import EVOLUTION_SUBMIT_FLOW
from tests.community.framework.flow import FlowContext
from tests.community.framework.flow_runner import run_flow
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
)


@pytest.mark.parametrize(
    "scenario", ["complete", "second_bot", "cancel", "expire", "handoff", "meeting", "remote_failure"]
)
def test_image_run(world, app_with_testing_modules, tmp_path, monkeypatch, scenario):
    monkeypatch.setenv("AIDESKTOP_ROOT", str(tmp_path))
    seed_control(world)
    configure_publisher(world)
    client = TestClient(app_with_testing_modules)
    env = get_current_env()
    examples = Path(__file__).resolve().parents[4] / "evolution/examples"
    strategy = examples / "image-strategies/persona-heading"
    evaluator = examples / "image-evaluators/persona-heading"
    meeting = scenario == "meeting"
    if meeting:
        strategy = examples / "image-strategies/meeting-llm"
        evaluator = examples / "image-evaluators/meeting-ifeval"
    image = "registry.test/plugins/heading@sha256:" + "4" * 64
    release = descriptor(
        StrategyImageManifest.model_validate_json(
            (strategy / "strategy.json").read_bytes()
        ),
        image,
        "a" * 40,
    )
    ev = evaluator_release()
    if meeting:
        ev = evaluation_release.descriptor(
            evaluation_release.EvaluationImageManifest.model_validate_json(
                (evaluator / "evaluator.json").read_bytes()
            ),
            "registry.test/evaluators/meeting@sha256:" + "d" * 64,
            "a" * 40,
        )
    config = replace(
        world.get(EvolutionControlConfig),
        builtin_data_tenant=DEFAULT_AVERNET_TENANT,
        smoke_env=env,
        smoke_bot=BOT,
        smoke_entity=ENTITY,
        smoke_strategy_image=image
        if not meeting
        else "registry.test/plugins/persona@sha256:" + "a" * 64,
        smoke_evaluator_image=evaluator_release()["registration"]["runtime"]["image"],
        meeting_strategy_image=image if meeting else "",
        meeting_evaluator_image=ev["registration"]["runtime"]["image"]
        if meeting
        else "",
        meeting_model="fixed" if meeting else "",
    )
    if scenario == "second_bot":
        config = replace(
            config, smoke_entity="", smoke_bot="", allow_all_bots_in_smoke_env=True,
            smoke_bots=[
                {"smoke_entity": "other", "smoke_bot": "first"},
                {"smoke_entity": ENTITY, "smoke_bot": BOT},
            ],
        )
    world.injector.binder.bind(EvolutionControlConfig, to=config)
    public = f"/openapi/v1/bots/{BOT}/evolution"
    params = {"user_id": OWNER, "entity_id": ENTITY}
    user = headers()

    def call(method, path, **kw):
        return client.request(
            method, public + path, params=params, headers=kw.pop("headers", user), **kw
        )

    assert client.post(PUBLISH, headers=AUTH, json=release).status_code == 201
    assert client.post(EVAL_PUBLISH, headers=EVAL_AUTH, json=ev).status_code == 201
    binding = dict(
        id="smoke",
        strategy="examples/add-persona-heading@1.0.0",
        evaluator="examples/persona-heading@1.0.0",
        verification_profile="persona-heading-smoke@1",
        budget=dict(max_usd=0, max_wall_clock_s=600),
        allowed_genes=["persona/SOUL.md"],
    )
    if meeting:
        binding.update(
            strategy="examples/meeting-llm@1.0.0",
            evaluator="examples/meeting-ifeval@1.0.0",
            verification_profile=MEETING,
            allowed_genes=[SKILL],
            budget=dict(max_wall_clock_s=1800, max_usd=1, max_rollouts=16),
        )
    saved = call(
        "PUT",
        "/bindings",
        headers=user | {"If-Match": '""'},
        json={
            "bindings": [binding]
            + (
                [
                    binding
                    | {"id": "free", "budget": {"max_usd": 0, "max_wall_clock_s": 600}},
                    binding
                    | {
                        "id": "wrong",
                        "verification_profile": "persona-heading-smoke@1",
                    },
                ]
                if meeting
                else []
            )
        },
    )
    assert saved.status_code == 200, saved.text

    def submit():
        return call("POST", "/runs", json={"binding_id": "smoke"})

    if meeting:
        for name in ("free", "wrong"):
            denied = call("POST", "/runs", json={"binding_id": name})
            assert (
                denied.status_code == 422
                and denied.json()["error"]["code"] == "binding_check_failed"
            )
    missing = submit()
    assert (
        missing.status_code == 409
        and missing.json()["error"]["code"] == "no_genome_baseline"
    )
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        from agentclaw.community.core.repository.protocols.bot import BotRepository

        device = f"local_dev_{BOT}"
        bid = world.get(DeviceBindingRepository).insert_binding(
            entity_id=ENTITY,
            entity_type="staff",
            device_id=device,
            device_provider="local",
            env=env,
            device_props={},
            status="ACTIVE",
            apply_reason="test",
            applied_by=OWNER,
        )
        world.get(BotRepository).update_by_owner(
            BOT, OWNER, {"device_id": device, "binding_id": bid}
        )
        asyncio.run(
            world.get(IdentityService).write_identity_file(
                "staff",
                ENTITY,
                BOT,
                "SOUL.md",
                "## Notes\nKeep me.\n",
                OWNER,
                engine_type="openclaw",
            )
        )
        registry = world.get(GenomeRegistryProtocol)
        bot = BotRef(ENTITY, BOT, OWNER, "openclaw", "personal")
        rec = asyncio.run(
            registry.capture(bot, created_by=Provenance(ProvenanceKind.USER, OWNER))
        )
        assert rec.revision.spec.persona
        parent = rec.revision.revision.id
        if meeting:
            text = (
                examples.parents[1]
                / "backend/docs/flows/examples/rsi-acceptance/meeting-actions-local/SKILL.md"
            ).read_text()
            parent = asyncio.run(
                registry.commit_patch(
                    bot,
                    GenomePatch.model_validate(
                        {
                            "patch_schema": 1,
                            "base": parent,
                            "ops": [
                                {
                                    "op": "skill.add",
                                    "name": "meeting-actions-local",
                                    "files": {"SKILL.md": text},
                                }
                            ],
                            "rationale": "Seed synthetic smoke fixture",
                            "evidence": ["eval:fixture"],
                        }
                    ),
                    created_by=Provenance(ProvenanceKind.USER, OWNER),
                    status=RevisionStatus.DRAFT,
                )
            ).revision.revision.id
        world.get(GenomeRefRepositoryProtocol).move(
            env=env,
            entity_id=ENTITY,
            bot_id=BOT,
            name="active",
            revision_id=parent,
            expected_revision_id=None,
            moved_kind="user",
            moved_actor=OWNER,
            run_id=None,
            reason="fixture",
            moved_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    ctx = FlowContext()
    ctx["bot_id"], ctx["entity_id"], ctx["user_id"] = BOT, ENTITY, OWNER
    flow = replace(
        EVOLUTION_SUBMIT_FLOW,
        steps=[replace(step, headers=user) for step in EVOLUTION_SUBMIT_FLOW.steps],
    )
    result = run_flow(flow, app_with_testing_modules, world, initial_context=ctx)
    for kind in ("strategy", "evaluator"):
        ref = f"{result[kind + '_id']}@{result[kind + '_version']}"
        assert result["pinned_" + kind] == binding[kind] == ref
    run = result["run_id"]
    assert submit().json()["data"]["run"] == run
    assert call("POST", "/runs", json={"binding_id": "different"}).status_code == 409
    dispatcher = world.get(EvolutionDispatcher)
    assert client.post("/api/internal/evolution-worker/v1/claim").status_code == 404
    stages = (
        ["parent"] * (8 if meeting else 1)
        + ["strategy"]
        + ["candidate"] * (8 if meeting else 1)
    )

    def execute(data):
        assert data["job"]["stage"] == stage
        assert not asyncio.run(dispatcher.dispatch_once(remote))
        if stage == "parent":
            assert data["attempt"] != data["job"]["evaluation"]["assignment_id"]
            assert "current_owner_id" not in data["job"]["evaluation"]["bot"]
            assert data["job"]["evaluation"]["bot"]["owner_id"] == OWNER
        if stage == "parent" and scenario in {"cancel", "expire"}:
            if scenario == "cancel":
                assert call("POST", f"/runs/{run}:cancel", json={}).status_code == 200
            else:
                monkeypatch.setattr(
                    "agentclaw.community.core.repository.implementations.evolution_runs.time",
                    lambda: data["deadline"] + 1,
                )
            return {"sandbox": "late", "result": {}}
        if scenario == "remote_failure":
            raise TimeoutError("unconfirmed create")
        path = strategy if stage == "strategy" else evaluator

        def plugin(job):
            proc = subprocess.run(
                [sys.executable, "-m", "avernet_evolution.plugins.offline_step"],
                env={
                    "PYTHONPATH": str(path),
                    "EVOLUTION_STRATEGY_MANIFEST": str(strategy / "strategy.json"),
                    "EVOLUTION_EVALUATOR_MANIFEST": str(evaluator / "evaluator.json"),
                    "RSI_INPUT": base64.b64encode(json.dumps(job).encode()).decode(),
                },
                capture_output=True,
                timeout=15,
                check=True,
            )
            return json.loads(proc.stdout)

        job = data["job"]
        if meeting:
            assert (data["model"], data["max_usd"]) == ("fixed", 1)
            assert job["text"].startswith(text.rstrip())
            assert ("## 会议交接示例" in job["text"]) == (stage == "candidate")
        if meeting and stage != "strategy":
            # Exercise the control wire; strict grading is separately tested with the real evaluator.
            obs = EvaluationInput.model_validate(job["evaluation"])
            assert obs.revision_id == job["revision"]
            score = int(stage == "candidate" and obs.case_id != CASES[0])
            result_record = obs.result_identity() | {"score": score}
        else:
            result_record = plugin(job)
            if meeting:
                result_record = plugin(continuation(job, result_record))
        out = {"sandbox": "test-" + stage, "result": result_record}
        if stage == "strategy" and scenario == "handoff":
            with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
                world.get(BotRepository).update_by_owner(
                    BOT,
                    OWNER,
                    {"ext": json.dumps({"owner_handoff": {"state": "pending"}})},
                )
        return out

    remote = SimpleNamespace(execute=execute)
    for stage in stages:
        assert asyncio.run(dispatcher.dispatch_once(remote))
        reason = call("GET", f"/runs/{run}").json()["data"]["run"]["end_reason"]
        if scenario in {"cancel", "expire", "remote_failure"} or (
            stage == "strategy" and scenario == "handoff"
        ):
            assert (
                reason
                == {
                    "cancel": "operator_cancelled",
                    "expire": "deadline_exceeded",
                    "remote_failure": "execution_unconfirmed",
                    "handoff": "result_refused",
                }[scenario]
            )
            assert not asyncio.run(dispatcher.dispatch_once(remote))
            assert (
                call("GET", f"/runs/{run}/candidates").json()["data"]["candidates"]
                == []
            )
            return
    row = call("GET", f"/runs/{run}").json()["data"]["run"]
    assert (row["scores"], row["verdict"]) == (
        {"parent": 0, "candidate": 7 / 8 if meeting else 1},
        "improved",
    )
    assert len(call("GET", f"/runs/{run}/candidates").json()["data"]["candidates"]) == 1
    events = call("GET", f"/runs/{run}/evidence").json()["data"]["events"]
    assert [e["details"]["stage"] for e in events] == stages
    for stage in ("parent", "candidate"):
        details = [e["details"] for e in events if e["details"]["stage"] == stage]
        assert [d["case_id"] for d in details] == (
            list(CASES) if meeting else ["persona-heading"]
        )
        assert all(d["seed"] == 1 for d in details)
        assert len({d["job_id"] for d in details}) == len(details)
        assert all(d["evidence_ref"] == f"eval:{d['job_id']}" for d in details)
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        assert registry.get_revision(bot, "active").revision.id == parent

    candidate = call("GET", f"/runs/{run}/candidates").json()["data"]["candidates"][0]
    path = f"/runs/{run}/review"
    decision = dict(decision="reject" if meeting else "approve", reason="inspected the diff",
                    expected_parent=parent, revision=candidate["revision"])
    assert call("POST", path, json=decision | {"expected_parent": "sha256:" + "0" * 64}).status_code == 409
    assert call("POST", path, json=decision | {"user_id": OWNER}).status_code == 422
    assert call("POST", path, headers=headers("other"), json=decision).status_code == 403
    assert call("GET", f"/runs/{run}").json()["data"]["run"]["review"] is None
    from agentclaw.community.core.bot_genome.promotion.applier import RevisionApplier
    from unittest.mock import Mock

    # Mock only delivery to the physical Bot; the ingress, SQL and Genome promotion are real.
    applier = world.get(RevisionApplier)
    start = Mock(return_value="ap_review")
    monkeypatch.setattr(applier, "start", start)
    reviewed = call("POST", path, json=decision)
    assert reviewed.status_code == 200, reviewed.text
    data = reviewed.json()["data"]
    assert call("POST", path, json=decision).json()["data"] == data
    assert call("POST", path, json=decision | {"decision": "approve" if meeting else "reject"}).status_code == 409
    assert call("GET", f"/runs/{run}").json()["data"]["run"]["review"] == data["review"]
    with avernet_tenant_scope(DEFAULT_AVERNET_TENANT):
        assert registry.get_revision(bot, "active").revision.id == parent
        if meeting:
            assert data["promotion"] is None
            start.assert_not_called()
        else:
            from agentclaw.community.core.apply_engine.completion import ApplyOutcome, StateCompletionHandlers
            from agentclaw.community.core.apply_engine.outcomes import ApplyStatus
            from agentclaw.community.core.bot_genome.compile import genome_state, GENOME_STATE_KIND

            start.assert_called_once()
            pid = data["review"]["authorization_id"]
            assert data["promotion"] == {"id": pid, "status": "applying", "apply_id": "ap_review"}
            world.get(StateCompletionHandlers)[GENOME_STATE_KIND].on_finished(
                env=env, entity_id=ENTITY, bot_id=BOT, state=genome_state(pid),
                outcome=ApplyOutcome("ap_review", ApplyStatus.SUCCEEDED, "fixture delivered"),
            )
            assert registry.get_revision(bot, "active").revision.id == candidate["revision"]
            assert call("POST", path, json=decision).json()["data"]["promotion"]["status"] == "applied"
            start.assert_called_once()


def test_restart_and_competing_claims_never_duplicate_an_assignment(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from agentclaw.community.api.evolution_run_service import RunConflict
    from agentclaw.community.core.repository.implementations.evolution_runs import (
        SqlRunJournal,
    )
    from agentclaw.community.plugins.community.database import CommunityDatabase

    url = f"sqlite:///{tmp_path / 'runs.sqlite'}"
    asyncio.run(CommunityDatabase(url).bootstrap())

    def journal():
        return SqlRunJournal(CommunityDatabase(url))

    submit_sync, claim_sync = Barrier(4), Barrier(4)

    def submit_then_claim(_):
        store = journal()
        submit_sync.wait(timeout=10)
        run = store.submit(
            "scope", "submission", "fingerprint", {"stage": "parent"}, 600
        )
        claim_sync.wait(timeout=10)
        return run, store.claim("scope")

    with ThreadPoolExecutor(4) as pool:
        attempts = list(pool.map(submit_then_claim, range(4)))
    assert len({run for run, _ in attempts}) == 1
    [winner] = [claim for _, claim in attempts if claim]
    assert journal().claim("scope") is None
    assert journal().get("scope", winner["id"]) == winner
    journal().move(winner, "queued", {"stage": "strategy"})
    with pytest.raises(RunConflict):
        journal().move(winner, "queued", {"stage": "strategy"})
    following = journal().claim("scope")
    assert (
        following["fence"] != winner["fence"]
        and following["payload"]["stage"] == "strategy"
    )
    completed = journal().move(following, "completed", following["payload"])
    monkeypatch.setattr(
        "agentclaw.community.core.repository.implementations.evolution_runs.time",
        lambda: completed["deadline"] + 1,
    )
    review_sync = Barrier(2)

    def review(decision):
        review_sync.wait(timeout=10)
        return journal().record_review(completed, {"decision": decision})

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(review, ("approve", "reject"))
    assert first == second == journal().get("scope", completed["id"])["payload"]["review"]
    assert journal().claim("scope") is None


def test_admitted_scope_allow_all_bots_in_smoke_env(monkeypatch):
    from fastapi import HTTPException
    from agentclaw.community.adapters.http.openapi_v1.evolution_offline import (
        admitted_scope,
    )

    monkeypatch.setattr(
        "agentclaw.community.adapters.http.openapi_v1.evolution_offline.get_current_env",
        lambda: "pre",
    )
    monkeypatch.setattr(
        "agentclaw.community.adapters.http.openapi_v1.evolution_offline.get_current_avernet_tenant",
        lambda: "default",
    )
    req = SimpleNamespace(method="GET")
    other_bot = SimpleNamespace(entity_id="other_entity", bot_id="other_bot")
    caller = SimpleNamespace(is_application=False)
    base_cfg = EvolutionControlConfig(
        catalog_source="backend",
        builtin_data_tenant="default",
        smoke_env="pre",
        smoke_entity="smoke_entity",
        smoke_bot="smoke_bot",
        smoke_strategy_image="registry.test/plugins/s@sha256:" + "1" * 64,
        smoke_evaluator_image="registry.test/plugins/e@sha256:" + "2" * 64,
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(admitted_scope(req, other_bot, "op", caller, base_cfg))
    assert exc.value.status_code == 503

    open_cfg = replace(base_cfg, allow_all_bots_in_smoke_env=True)
    from agentclaw.community.api.evolution_run_service import key as run_scope_key

    env, tenant, scope = asyncio.run(
        admitted_scope(req, other_bot, "op", caller, open_cfg)
    )
    assert (env, tenant) == ("pre", "default")
    assert scope == run_scope_key("pre", "default", "other_entity", "other_bot")

    monkeypatch.setattr(
        "agentclaw.community.adapters.http.openapi_v1.evolution_offline.get_current_env",
        lambda: "prod",
    )
    with pytest.raises(HTTPException) as prod_exc:
        asyncio.run(admitted_scope(req, other_bot, "op", caller, open_cfg))
    assert prod_exc.value.status_code == 503

    with pytest.raises(ValueError, match="allow_all_bots_in_smoke_env"):
        EvolutionControlConfig(
            catalog_source="backend",
            builtin_data_tenant="default",
            smoke_env="prod",
            smoke_entity="smoke_entity",
            smoke_bot="smoke_bot",
            allow_all_bots_in_smoke_env=True,
        )

