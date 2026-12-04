"""Execution-plane contracts; the trusted fixture invokes only the checked-in smoke plugin."""

import asyncio
import hashlib
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from test_rule_verifier import _Genome, _ref

from avernet_evolution.core.evolution_verify import VerdictStatus
from avernet_evolution.evaluation_release import EvaluationImageManifest
from avernet_evolution.evaluation_sdk import (
    BotRef,
    Case,
    CaseOrigin,
    CaseOriginKind,
    ExecutorKind,
    Grade,
    RolloutRecord,
    Split,
    VerificationMethod,
)
from avernet_evolution.evaluation_wire import MAX_RESULT_BYTES, EvaluationInput, validated_score
from avernet_evolution.plugins.verifiers.composed import build_composed_verifier, markdown_secret_scan
from avernet_evolution.plugins.verifiers.image import image_method

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/image-evaluators/persona-heading"
MANIFEST = EvaluationImageManifest.model_validate_json((EXAMPLE / "evaluator.json").read_bytes())
IMAGE = "test.invalid/persona-heading@sha256:" + "a" * 64
BOT = BotRef("entity", "bot", "owner", "local", "personal")
PARENT, CANDIDATE = ["sha256:" + c * 64 for c in "ab"]
CASE = Case(
    "persona-heading",
    MANIFEST.ref,
    1,
    Split.VALIDATION,
    "sha256:" + hashlib.sha256(b"SOUL.md has a Markdown H1/v1").hexdigest(),
    CaseOrigin(CaseOriginKind.AUTHORED),
    "Markdown H1 present",
)
JOB = EvaluationInput(
    assignment_id="0" * 32, evaluator=MANIFEST.ref, bot=BOT, revision_id=PARENT, case_id=CASE.case_id, seed=1
)


@pytest.mark.parametrize(
    "patch",
    [
        {"seed": True},
        {"seed": 1.0},
        {"seed": 2},
        {"assignment_id": "1" * 32},
        {"evaluator": "other"},
        {"case_id": "other"},
        {"revision_id": CANDIDATE},
        {"verdict": "accept"},
        *[{"score": x} for x in ("1", False, -1, 2, float("nan"), float("inf"))],
    ],
)
def test_result_must_match_attempt_and_contain_only_one_numeric_score(patch):
    raw = json.dumps(JOB.result_identity() | {"score": 1} | patch).encode()
    with pytest.raises(ValueError, match="^invalid evaluation result$"):
        validated_score(JOB, raw)


def test_result_size_encoding_and_framing_are_checked():
    good = json.dumps(JOB.result_identity() | {"score": 0.5}).encode()
    assert validated_score(JOB, good) == 0.5
    for bad in (
        good[:-1] + b',"score":1}',
        good + b"{}",
        good + b" " * MAX_RESULT_BYTES,
        b"\xff",
        b"[]",
        b"{}",
    ):
        with pytest.raises(ValueError, match="^invalid evaluation result$"):
            validated_score(JOB, bad)


class ExampleProcess:
    """Only for these two prepared directories and this source example; not a sandbox or image pull."""

    executor_kind = ExecutorKind.LOCAL_SANDBOX

    def __init__(self, dirs):
        self.dirs = dirs
        self.jobs = []

    async def run(self, image, job):
        assert image == IMAGE and job.bot == BOT
        self.jobs.append(job)
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "avernet_evolution.plugins.evaluation_worker",
            cwd=self.dirs[job.revision_id],
            env={"PYTHONPATH": str(EXAMPLE), "EVOLUTION_EVALUATOR_MANIFEST": str(EXAMPLE / "evaluator.json")},
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            proc.stdin.write(job.model_dump_json().encode())
            await proc.stdin.drain()
            proc.stdin.close()
            try:
                await proc.stdout.readexactly(MAX_RESULT_BYTES + 1)
            except asyncio.IncompleteReadError as eof:
                return await proc.wait(), eof.partial
            raise ValueError("excess output")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none", "replay", "exit", "provider"])
async def test_image_method_in_existing_paired_verifier(tmp_path, fault):
    files = {PARENT: {"persona/SOUL.md": b"plain"}, CANDIDATE: {"persona/SOUL.md": b"# Heading"}}
    genome = _Genome(files)
    directories = {}
    for i, (rev, snapshot) in enumerate(files.items()):
        directories[rev] = tmp_path / str(i)
        (directories[rev] / "persona").mkdir(parents=True)
        (directories[rev] / "persona/SOUL.md").write_bytes(snapshot["persona/SOUL.md"])

    class Provider(ExampleProcess):
        async def run(self, image, job):
            if fault == "provider":
                raise RuntimeError("PRIVATE PROVIDER DETAIL")
            code, raw = await super().run(image, job)
            if fault == "replay" and len(self.jobs) == 2:
                return 0, json.dumps(self.jobs[0].result_identity() | {"score": 1}).encode()
            return (1 if fault == "exit" else code), raw

    provider = Provider(directories)
    method = image_method(manifest=MANIFEST, image=IMAGE, cases=(CASE,), sandbox=provider)

    # Two independent fixture checks; the image contributes only validation.
    async def regression_execute(bot, rev, case, seed):
        snapshot = await genome.snapshot_files(await genome.resolve_revision(bot, rev), bot=bot)
        present = bool(snapshot.get("persona/SOUL.md", b"").strip())
        return RolloutRecord(case.case_id, rev, seed, ExecutorKind.LOCAL_SANDBOX, grade=Grade(float(present)))

    async def regression_grade(case, rollout):
        return rollout.grade

    regression_case = replace(
        CASE,
        case_id="persona-nonempty",
        name="SOUL.md is not empty",
        split=Split.REGRESSION,
        digest="sha256:" + hashlib.sha256(b"nonempty/v1").hexdigest(),
    )
    regression = VerificationMethod(
        "persona", "fixture-nonempty@1", (regression_case,), regression_execute, regression_grade
    )
    verifier = build_composed_verifier(
        genome, methods=[method, regression, markdown_secret_scan(genome, "persona")]
    )
    candidate = replace(
        _ref(),
        candidate_id=CANDIDATE,
        revision=CANDIDATE,
        parent_revision=PARENT,
        bot=BOT,
        bot_id=BOT.bot_id,
        bot_owner_id=BOT.owner_id,
    )
    await verifier.verify(candidate)
    verdict = await verifier.settle(CANDIDATE, run_id=candidate.run_id)
    if fault == "none":
        assert verdict.status is VerdictStatus.ACCEPT, verdict.reasons
        assert verdict.splits[Split.VALIDATION].mean_delta == 1
        assert {j.revision_id for j in provider.jobs} == {PARENT, CANDIDATE}
        assert len({j.assignment_id for j in provider.jobs}) == len(provider.jobs) == 2
    else:
        assert verdict.status is VerdictStatus.INCONCLUSIVE
        reason = {
            "replay": "invalid evaluation result",
            "exit": "evaluation sandbox exited unsuccessfully",
            "provider": "evaluation sandbox unavailable",
        }[fault]
        assert verdict.reasons == (f"evaluation failed: {reason}",)


@pytest.mark.asyncio
async def test_timeout_cancels_transport_and_does_not_grade():
    class Slow:
        executor_kind = ExecutorKind.LOCAL_SANDBOX
        cancelled = False

        async def run(self, image, job):
            try:
                await asyncio.Future()
            finally:
                self.cancelled = True

    provider = Slow()
    case = replace(CASE, timeout_s=1)
    method = image_method(manifest=MANIFEST, image=IMAGE, cases=(case,), sandbox=provider)
    with pytest.raises(RuntimeError, match="deadline exceeded"):
        await method.execute(BOT, PARENT, case, 1)
    assert provider.cancelled


def test_never_dispatch_by_tag_or_use_strategy_supplied_cases():
    provider = ExampleProcess({})
    for image, cases in [
        (IMAGE + ":latest", (CASE,)),
        (IMAGE, ()),
        (IMAGE, (CASE, CASE)),
        (IMAGE, (replace(CASE, origin=CaseOrigin(CaseOriginKind.STRATEGY)),)),
        (IMAGE, (replace(CASE, split=Split.TRAIN),)),
    ]:
        with pytest.raises(ValueError):
            image_method(manifest=MANIFEST, image=image, cases=cases, sandbox=provider)
