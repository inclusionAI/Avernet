"""A fresh evaluation must reuse, never claim, the original Bot candidate."""

import json
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from avernet_evolution.core.evolution_verify.rsi_gate import PromotionCeiling

import pytest
from sqlalchemy import create_engine
from tests.community.core.bot_genome import service_fixtures
from tests.community.core.bot_genome.example_blobs import (
    SUPPORT_BOT,
    load_patch,
    spec_of,
)
from tests.community.core.bot_genome.service_fixtures import OWNER, RUN, World
from tests.community.core.bot_genome.test_capture import FakeReader

from agentclaw.community.core.bot_genome.models import RevisionStatus, RunScope
from agentclaw.community.core.evolution_runs.control.bot_evaluation import (
    BotEvalBinding,
    BotEvalPair,
    MountedBotEvaluation,
    _soul,
)
from agentclaw.community.core.evolution_runs.control import bot_profiles, draft_jobs
from agentclaw.community.core.evolution_runs.control.bot_workspace import (
    EvalParentMismatch,
)
from agentclaw.community.core.evolution_runs.control.cases import conditions
from agentclaw.community.core.evolution_runs.control.review import review
from agentclaw.community.core.evolution_runs.mount_run_coordinator import (
    MountRunCoordinator,
)
from agentclaw.community.core.evolution_runs.control.objects import digest, encode
from agentclaw.community.core.evolution_runs.control.submissions import candidate_id


BOT = replace(service_fixtures.BOT, bot_type="service")


class Binding(BotEvalBinding):
    async def create_environment(self, *args, default_tag, **kwargs):
        self.tag = self.device_id = default_tag
        self.version_id = self.binding_id = (
            1 if default_tag.startswith("eval-p-") else 2
        )
        return {"sandbox_id": self.device_id, "binding_id": self.binding_id}

    async def materialize_desired_state(self, sandbox_id, desired_state, content):
        pass

    async def exchange(self, *, sandbox_id, session_id, prompt, seed):
        return self.tag, "covered" if self.binding_id == 2 else "missing"

    async def destroy_environment(self, *args, **kwargs):
        pass

    async def renew_environment_ttl(self, *args, **kwargs):
        raise AssertionError("unexpected renewal")


class Runner(MountedBotEvaluation):
    def resolve(self, spec):
        return BOT

    def validate_target(self, gene):
        assert gene == "persona/SOUL.md"

    @asynccontextmanager
    async def open_pair(self, bot, snapshot, before, after):
        registry = self.registry.get()
        assert before != after
        yield BotEvalPair(Binding(bot, registry), Binding(bot, registry), 12, 7, 30)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "recorded",
        "strategy_only",
        "other_owner",
        "changed_patch",
        "missing_ref",
        "wrong_revision",
    ],
)
async def test_appended_evaluation_reuses_real_candidate(
    tmp_path, monkeypatch, scenario
):
    # The evaluator reads the registry on worker threads. Share a file-backed DB.
    monkeypatch.setattr(
        service_fixtures,
        "create_engine",
        lambda *a, **kw: create_engine(f"sqlite:///{tmp_path / 'genome.db'}"),
    )
    world = World(tmp_path)
    world.reader = FakeReader.from_spec(spec_of(SUPPORT_BOT))
    registry = world.registry
    await registry.capture(BOT, created_by=OWNER)
    patch = load_patch("01-file-edit.json")
    patch = patch.model_copy(update={"ops": patch.ops[:1]})
    revision = None
    if scenario != "strategy_only":
        first = await registry.commit_patch(
            BOT,
            patch,
            created_by=RUN,
            status=RevisionStatus.CANDIDATE,
            run=RunScope(RUN.run_id, RUN.actor, ("persona/SOUL.md",)),
        )
        revision = first.revision.revision.id
    if scenario == "changed_patch":
        patch = patch.model_copy(
            update={"rationale": "a different patch with the same output"}
        )
    raw = patch.model_dump_json().encode()
    cases = [{"turns": ["diagnose"], "keywords": ["covered"]}]
    spec = {
        "operator": BOT.owner_id,
        "strategy_ref": RUN.actor,
        "evaluator_ref": "test@1",
        "bot_eval_cases": cases,
        "conditions_sha256": conditions(cases),
        "bot_experience": {
            "bot_id": BOT.bot_id,
            "owner_id": BOT.owner_id,
            "actor_id": BOT.owner_id,
            "revision_ref": patch.base,
        },
        "api": {
            "owner": BOT.owner_id,
            "tenant": "test",
            "environment": "dev",
            "mode": "strategy_and_eval",
            "request": {"evaluation": {"profile_ref": "test"}},
        },
    }
    candidate = {"patch_sha256": "sha256:" + digest(raw)}
    parent = {
        "id": RUN.run_id,
        "scope": "bot",
        "state": "completed",
        "payload": {
            "spec": spec,
            "candidate": candidate,
            "parent_revision": patch.base,
            "candidate_revision": revision,
            "next_round_run_id": "interrupted",
        },
    }
    api = spec["api"] | {
        "mode": "evaluation",
        "parent_run_id": RUN.run_id,
        "candidate_id": candidate_id(parent),
    }
    row = {
        "id": "new_eval",
        "scope": "bot",
        "state": "running",
        "payload": {"spec": spec | {"api": api}, "candidate": candidate},
    }
    prefix = "rsi/runs/new_eval/"
    storage = {
        prefix + "input/parent_genome/owner.json": encode({"owner": BOT.owner_id}),
        prefix + "input/parent_genome/manifest.json": encode({"id": patch.base}),
        prefix + "input/parent_genome/files/persona/SOUL.md": _soul(
            registry, BOT, patch.base
        ),
        prefix + "output/candidate/genome_patch.json": raw,
    }

    def move(current, state, payload):
        assert current["id"] == "new_eval"
        current.update(state=state, payload=payload)
        return current

    journal = NS(
        get=lambda scope, rid: parent if (scope, rid) == ("bot", RUN.run_id) else None,
        move=move,
    )
    runner = Runner(
        registry=NS(get=lambda: registry),
        chats=None,
        feedback=None,
        evaluator_ref="test@1",
        ttl_minutes=60,
        max_duration_s=120,
    )
    refs = registry.list_refs(BOT)
    commit = AsyncMock(wraps=registry.commit_patch)
    monkeypatch.setattr(registry, "commit_patch", commit)
    if scenario == "missing_ref":
        monkeypatch.setattr(registry, "list_refs", lambda _: [])
    if scenario == "other_owner":
        api["owner"] = "different"
    if scenario == "wrong_revision":
        parent["payload"]["candidate_revision"] = patch.base
    store = NS(read_bytes=storage.get, write_bytes=storage.__setitem__)
    if scenario not in ("recorded", "strategy_only"):
        with pytest.raises(EvalParentMismatch):
            await runner.evaluate(row, journal, store)
        commit.assert_not_awaited()
        assert prefix + "eval/output/result.json" not in storage
        return
    await runner.evaluate(row, journal, store)
    if scenario == "strategy_only":
        commit.assert_awaited_once()
        revision = row["payload"]["candidate_revision"]
        assert (
            registry.get_revision(BOT, revision).revision.created_by.run_id
            == RUN.run_id
        )
    else:
        commit.assert_not_awaited()
        assert registry.list_refs(BOT) == refs
    assert row["payload"]["candidate_revision"] == revision
    assert row["payload"]["bot_eval_pair"]["candidate"]["cases"][0]["passed"] is True
    assert (
        json.loads(storage[prefix + "eval/output/result.json"])["run_id"] == "new_eval"
    )

    # Settle the actual paired files, then exercise approval and draft evidence.
    output = tmp_path / "eval"
    for path, data in storage.items():
        if path.startswith(prefix + "eval/output/"):
            file = output / path.removeprefix(prefix + "eval/output/")
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_bytes(data)
    result = MountRunCoordinator(Mock(), Mock()).settle_evaluation_output(
        scope="bot",
        run_id=row["id"],
        output_dir=output,
        expected_ref="test@1",
        ceiling=PromotionCeiling.NONE,
        repo_patches=(),
    )
    assert result.gate.verdict.value == "PASS"
    row["state"] = "completed"
    row["payload"]["gate"] = {"verdict": result.gate.verdict.value}
    profile = {
        "profile_id": "bp_" + bot_profiles._profile_digest(row["payload"]["spec"]),
        "conditions_sha256": spec["conditions_sha256"],
        "status": "approved",
        "evaluation": {"profile_ref": "test", "cases": cases},
    }
    ctx = NS(
        row=lambda rid: row if rid == row["id"] else parent,
        registry=NS(read=storage.get),
        objects=NS(read=lambda *a, **kw: profile),
        actor=NS(owner=BOT.owner_id),
        journal=NS(record_review=lambda _, doc: doc),
    )
    decision = review(
        ctx,
        parent,
        {
            "decision": "approve",
            "reason": "fresh evaluation",
            "candidate_id": candidate_id(parent),
            "evaluation_id": row["id"],
        },
    )
    assert decision["evidence_sha256"] and decision["evaluation_id"] == row["id"]
    assert draft_jobs.evidence(ctx, parent, row)[0] == raw
