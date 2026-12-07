"""Offline plugin pair: the evaluator sees the applied candidate, not a hand-written passing file."""

import subprocess
import sys
from pathlib import Path

import pytest
from avernet_genome.canonical import sha256_digest
from avernet_genome.models import BotRef
from avernet_genome.mutation_scope import FrozenMutationScope, mutation_problems
from avernet_genome.text_edits import apply_edits

from avernet_evolution.core.evolution_strategy import StaticRevision, build_context
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.evaluation_release import EvaluationImageManifest
from avernet_evolution.evaluation_wire import EvaluationInput, validated_score
from avernet_evolution.plugins.entrypoint import image_strategy
from avernet_evolution.strategy_release import descriptor

BOT = BotRef("endpoint-entity", "endpoint-bot", "endpoint-owner", "openclaw", "personal")

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
STRATEGY = EXAMPLES / "image-strategies/persona-heading"
EVALUATOR = EXAMPLES / "image-evaluators/persona-heading"
TARGET = "persona/SOUL.md"
SCOPE = FrozenMutationScope(targets=(TARGET,))


@pytest.fixture
def strategy(monkeypatch):
    monkeypatch.syspath_prepend(str(STRATEGY))
    manifest = StrategyImageManifest.model_validate_json((STRATEGY / "strategy.json").read_bytes())
    release = descriptor(manifest, "example.test/heading@sha256:" + "1" * 64, "2" * 40)
    registration = release["registration"]
    assert registration["needs"] == {"candidates@1": {}}
    assert [(s.gene, s.include, s.operations) for s in manifest.mutation_capability] == [
        ("persona", ("SOUL.md",), ("update",))
    ]
    return image_strategy(manifest)[manifest.ref]()


def context(text, scope=SCOPE, granted=("candidates@1",)):
    files = {"persona/AGENTS.md": "Leave this alone."}
    if text is not None:
        files[TARGET] = text
    return build_context(
        parent=StaticRevision(id="sha256:" + "a" * 64, seq="1", files=files),
        mutation_scope=scope,
        granted=list(granted),
    )


def score(directory, revision, text, assignment_id):
    (directory / "persona").mkdir(parents=True)
    (directory / TARGET).write_bytes(text.encode())
    manifest_path = EVALUATOR / "evaluator.json"
    manifest = EvaluationImageManifest.model_validate_json(manifest_path.read_bytes())
    job = EvaluationInput(
        assignment_id=assignment_id,
        evaluator=manifest.ref,
        bot=BOT,
        revision_id=revision,
        case_id="persona-heading",
        seed=1,
    )
    result = subprocess.run(
        [sys.executable, "-m", "avernet_evolution.plugins.evaluation_worker"],
        env={"PYTHONPATH": str(EVALUATOR), "EVOLUTION_EVALUATOR_MANIFEST": str(manifest_path)},
        cwd=directory,
        input=job.model_dump_json().encode(),
        capture_output=True,
        timeout=15,
        check=True,
    )
    return validated_score(job, result.stdout)


async def test_submitted_patch_improves_independent_heading_score(strategy, tmp_path):
    original = "## Notes\n\nKeep all original content."
    ctx = context(original)
    summary = await strategy.run(ctx)
    [(cid, candidate)] = ctx.candidates.submitted.items()
    assert cid in summary.summary and candidate.patch.base == ctx.parent.id
    assert not mutation_problems(candidate.patch, SCOPE)
    [op] = candidate.patch.ops
    assert (op.op, op.target) == ("file.edit", TARGET)
    updated = apply_edits(original, op.edits)
    assert updated == "# Persona\n\n" + original
    assert await ctx.parent.read(TARGET) == original.encode()
    assert score(tmp_path / "parent", ctx.parent.id, original, "1" * 32) == 0
    assert score(tmp_path / "candidate", sha256_digest(updated.encode()), updated, "2" * 32) == 1
    next_ctx = context(updated)
    noop = await strategy.run(next_ctx)
    assert not noop.metrics and "no candidate" in noop.summary
    assert not next_ctx.candidates.submitted


@pytest.mark.parametrize(
    "text,scope,grants,error",
    [
        ("plain", None, ["candidates@1"], ValueError),
        ("plain", FrozenMutationScope(targets=(TARGET,), pins=(TARGET,)), ["candidates@1"], ValueError),
        ("plain", SCOPE, [], ValueError),
        (None, SCOPE, ["candidates@1"], FileNotFoundError),
    ],
)
async def test_no_authorized_existing_target_means_no_candidate(strategy, text, scope, grants, error):
    ctx = context(text, scope, grants)
    with pytest.raises(error):
        await strategy.run(ctx)
    assert not ctx.candidates.submitted


@pytest.mark.parametrize("stage", ["parent", "strategy", "candidate"])
async def test_ci_probe_uses_real_image_entrypoint(stage, monkeypatch):
    from avernet_evolution.plugins.offline_step import execute
    from avernet_evolution.plugins.persona_probe import fixture, verify

    monkeypatch.syspath_prepend(str(STRATEGY))
    monkeypatch.syspath_prepend(str(EVALUATOR))
    monkeypatch.setenv("EVOLUTION_STRATEGY_MANIFEST", str(STRATEGY / "strategy.json"))
    monkeypatch.setenv("EVOLUTION_EVALUATOR_MANIFEST", str(EVALUATOR / "evaluator.json"))
    job = fixture(stage, "a" * 32)
    verify(job, await execute(job))
