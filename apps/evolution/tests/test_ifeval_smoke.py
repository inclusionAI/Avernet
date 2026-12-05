import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from avernet_genome.models import BotRef

from avernet_evolution.composition import compose
from avernet_evolution.core.evolution_promote import (
    CandidateFacts,
    GateOutcome,
    PromotionNotReady,
    RiskTier,
    decide,
)
from avernet_evolution.core.evolution_promote.manual import ManualPromotionService
from avernet_evolution.core.evolution_verify import CandidateRef
from avernet_evolution.local import BOT, build_local_platform
from avernet_evolution.plugins.verifiers.ifeval import (
    PROFILE,
    SOUL,
    Sandbox,
    build_verifier,
)
from avernet_evolution.plugins.verifiers.ifeval import dataset as ds
from avernet_evolution.plugins.verifiers.ifeval.__main__ import Exports


@pytest.fixture
def data(tmp_path, monkeypatch):
    # Synthetic rows; exercise the parser without a network dependency. The CLI
    # separately runs against the real pinned file (documented opt-in test).
    path = tmp_path / "data"
    path.write_text(
        "\n".join(
            json.dumps(
                {
                    "key": k,
                    "prompt": str(k),
                    "instruction_id_list": ["startend:quotation" if i % 2 else "punctuation:no_comma"],
                }
            )
            for i, k in enumerate(ds.KEYS)
        )
    )
    monkeypatch.setattr(ds, "SHA256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_dataset_fails_closed_and_scores_strictly(data):
    qs = ds.load_questions(data)
    assert [q.case.split.value for q in qs] == ["validation"] * 4 + ["regression"] * 4
    assert [qs[0].score(t) for t in ["", "hi, Mary", "hello"]] == [0, 0, 1]
    assert [qs[1].score(t) for t in ['"', "“hi”", ' "hi" ']] == [0, 0, 1]
    data.write_bytes(data.read_bytes() + b" ")
    with pytest.raises(ValueError, match="digest"):
        ds.load_questions(data)


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("paired", "accept"),
        ("failed", "inconclusive"),
        ("scope", "inconclusive"),
        ("partial", "inconclusive"),
    ],
)
async def test_service(data, tmp_path, mode, expected):
    evidence = tmp_path / "out"
    evidence.mkdir(mode=0o700)
    genome = Exports(b"old", b"new")
    old, new = genome.snapshots
    if mode == "scope":
        genome.snapshots[new]["persona/USER.md"] = b"changed"
    sandbox = SimpleNamespace(image="test", model="test", turn=AsyncMock())

    def respond(soul, prompt):
        if mode == "failed" or (mode == "partial" and prompt == str(ds.KEYS[2])):
            raise AssertionError("private adapter payload")
        return ('"ok"' if soul == "new" else "old, bad"), 5

    sandbox.turn.side_effect = respond
    verifier = build_verifier(genome=genome, dataset=data, evidence=evidence, sandbox=sandbox)
    bot = BotRef("entity", "bot", "owner", "openclaw", "personal")
    candidate = CandidateRef("candidate", bot.owner_id, bot.bot_id, new, old, "run", bot)
    await verifier.verify(candidate, PROFILE)
    verdict = await verifier.settle("candidate", PROFILE, run_id="run")
    assert verdict.status.value == expected
    if mode in {"failed", "partial"}:
        assert verdict.reasons == ("evaluation failed: AssertionError",)
    scorecard = verdict.benchmark_report.public_summary()
    assert scorecard["total"] == 8
    assert scorecard["completed"] == {"paired": 8, "partial": 2}.get(mode, 0)
    for i, row in enumerate(scorecard["items"]):
        assert (row["candidate"], row["parent"]) == ((1, 0) if i < scorecard["completed"] else (None, None))
    assert (scorecard["candidate_points"], scorecard["parent_points"]) == (
        (8, 0) if mode == "paired" else (None, None)
    )
    if mode == "paired":
        assert sandbox.turn.await_count == 16
        records = [json.loads(p.read_text()) for p in evidence.iterdir() if not p.suffix]
        for q in ds.load_questions(data):
            assert {(r["revision"], r["seed"]) for r in records if r["case"] == q.case.case_id} == {
                (new, 1),
                (old, 1),
            }
        assert len(list(evidence.glob("*.grade"))) == 16
    if mode == "scope":
        sandbox.turn.assert_not_awaited()
    assert genome.snapshots[old] == {SOUL: b"old"}


async def test_smoke_never_delivered():
    facts = CandidateFacts("c", RiskTier.T0, "accept", evaluation_only=True)
    assert decide(facts, ceiling=RiskTier.T2).outcome == GateOutcome.NOT_PROMOTABLE
    assert (
        decide(replace(facts, evaluation_only=False), ceiling=RiskTier.T2).outcome == GateOutcome.AUTO_PROMOTE
    )
    runs = Mock(get=AsyncMock(return_value=SimpleNamespace(verification_profile=PROFILE)))
    store = Mock()
    store.replay.return_value = store.get.return_value = None
    delivery = Mock(get=AsyncMock(return_value=None), apply=AsyncMock())
    svc = ManualPromotionService(
        store=store,
        runs=runs,
        genome=Mock(),
        delivery=delivery,
        checks=None,
        kills=Mock(),
    )
    with pytest.raises(PromotionNotReady, match="evaluation-only"):
        await svc.authorize(
            "bot",
            "c",
            run_id="r",
            revision="new",
            parent="old",
            reason="test",
            actor="a",
            user_id="u",
            key="k",
        )
    # Even if an authorization already exists, no new Apply may be issued.
    store.get.return_value = {
        "user_id": "u",
        "run_id": "r",
        "revision_id": "new",
        "parent_revision_id": "old",
    }
    with pytest.raises(PromotionNotReady, match="evaluation-only"):
        await svc.apply("bot", "c", authorization_id="auth", user_id="u")
    delivery.apply.assert_not_awaited()


async def test_sandbox_requires_immutable_image_and_internal_network(monkeypatch):
    with pytest.raises(ValueError):
        Sandbox("image:latest", "bridge", "model")
    docker = AsyncMock(return_value=b"false bridge")
    monkeypatch.setattr("avernet_evolution.plugins.verifiers.ifeval.runtime._docker", docker)
    with pytest.raises(ValueError, match="internal bridge"):
        await Sandbox("sha256:" + "0" * 64, "lab", "model").turn("soul", "prompt")
    assert docker.await_count == 1


async def test_strategy_run_with_eval_only_profile_keeps_active(settings, data, tmp_path):
    platform = await build_local_platform(settings)
    evidence = tmp_path / "run-evidence"
    evidence.mkdir(mode=0o700)
    parent = await platform.genome.resolve_revision(BOT, "active")
    original = (await platform.genome.snapshot_files(parent, bot=BOT))[SOUL].decode()
    turn = AsyncMock(side_effect=lambda soul, prompt: ("old, bad" if soul == original else '"ok"', 5))
    # The dedicated lab explicitly allows only its installed profile; the ordinary
    # LocalGovernance and production platform keep their own allowlists.
    platform.governance.profile_problems = AsyncMock(side_effect=lambda p: [] if p == PROFILE else [p])
    from avernet_evolution.plugins.verifiers import build_rule_verifier
    from avernet_evolution.plugins.verifiers.ifeval import install_profile

    verifier = platform.verification = build_rule_verifier(platform.genome)
    previous = dict(verifier.profiles)
    evidence.chmod(0o770)  # simulate fsGroup widening after a PVC remount
    install_profile(
        verifier,
        genome=platform.genome,
        dataset=data,
        evidence=evidence,
        sandbox=SimpleNamespace(image="test", model="test", turn=turn),
    )
    assert evidence.stat().st_mode & 0o777 == 0o700
    assert all(verifier.profiles[k] is v for k, v in previous.items())
    runtime = await compose(settings, platform)
    try:
        await runtime.api.put_bindings(
            BOT,
            [
                {
                    "id": "lab",
                    "strategy": "local/identity-hardening@1.0.0",
                    "trigger": {"manual": True},
                    "parent": "active",
                    "allowed_genes": ["persona"],
                    "verification_profile": PROFILE,
                    "budget": {"max_usd": 0.1, "max_wall_clock_s": 60},
                    "params": {},
                    "auto_promote_ceiling": "T2",
                }
            ],
            expected_etag=None,
            actor=BOT.owner_id,
        )
        run = (
            await runtime.api.submit_run(
                BOT,
                {"binding_id": "lab", "idempotency_key": "lab-test"},
                actor=BOT.owner_id,
            )
        )["run"]
        assert await runtime.runner.tick() == 1
        [candidate] = (await runtime.api.run_candidates(BOT, run))["candidates"]
        cid = candidate["candidate_id"]
        verdict = await verifier.settle(cid, PROFILE, run_id=run)
        assert verdict.status.value == "accept", verdict.reasons
        assert turn.await_count == 16
        events = (await runtime.api.run_evidence(BOT, run))["events"]
        progress = [e["details"] for e in events if e["kind"] == "verdict.progress"]
        assert progress == [{"candidate_id": cid, "completed": n, "total": 9} for n in range(10)]
        report = await runtime.api.candidate_report(BOT, cid)
        assert report["gate"]["outcome"] == "not_promotable"
        scores = report["benchmark_report"]
        assert report["verification_profile"] == PROFILE
        assert scores["candidate_points"] == scores["total"] == scores["completed"] == 8
        assert scores["parent_points"] == 0
        assert scores["items"][0] == {
            "case_id": "ifeval-mini@1/1162",
            "instruction": "punctuation:no_comma",
            "split": "validation",
            "parent": 0,
            "candidate": 1,
        }
        assert report["review"] is None
        assert (await runtime.api.review_queue(BOT))["total"] == 0
        assert (await platform.genome.resolve_revision(BOT, "active")).revision.id == parent.revision.id
    finally:
        await runtime.close()


async def test_kubernetes_truncated_model_turn_is_not_graded_and_job_is_deleted(monkeypatch):
    from avernet_evolution.plugins.verifiers.ifeval import kubernetes as k

    def response(value):
        return Mock(json=Mock(return_value=value), status_code=200)

    kube, models, io = AsyncMock(), AsyncMock(), AsyncMock()
    kube.post.return_value = response({"metadata": {"uid": "test"}})
    kube.get.return_value = response({"items": [{"status": {"phase": "Running", "podIP": "127.0.0.1"}}]})
    kube.request.return_value = response({})
    io.get.return_value = response({})
    io.post.return_value = response({"messages": [{"role": "user", "content": "test"}]})
    cm = AsyncMock()
    cm.__aenter__.return_value = io
    monkeypatch.setattr(k.httpx, "AsyncClient", lambda **kw: cm)
    models.complete.return_value = SimpleNamespace(text='"partial"', tokens=12, finish_reason="length")
    s = k.KubernetesSandbox(
        kube, models, namespace="test", image="local/engine@sha256:" + "a" * 64, model="model"
    )
    with pytest.raises(RuntimeError, match="exchange failed"):
        await s.turn("private test soul", "private test prompt")
    assert io.post.await_count == 1  # never /finish with a manufactured successful answer
    job = kube.post.await_args.kwargs["json"]
    assert (
        "private test" not in str(job) and not job["spec"]["template"]["spec"]["automountServiceAccountToken"]
    )
    assert kube.request.await_args.args == (
        "DELETE",
        f"/apis/batch/v1/namespaces/test/jobs/{job['metadata']['name']}",
    )
