"""Opt-in evaluation-only OpenClaw SOUL projection, not a production Bot replica."""

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

from ....core.evolution_verify import Cost, ExecutorKind, Grade, RolloutRecord
from ....core.evolution_verify.benchmark import BenchmarkItem, BenchmarkReport
from ..composed import VerificationMethod, build_composed_verifier, markdown_secret_scan
from .dataset import SHA256, Question, load_questions
from .runtime import Sandbox

PROFILE = "eval-only/ifeval-persona@1"
SOUL = "persona/SOUL.md"


def build_verifier(*, genome: Any, dataset: Path, evidence: Path, sandbox: Sandbox):
    """Standalone/exclusive trusted platform verifier. Never replaces another profile implicitly."""
    questions = load_questions(dataset)
    return _compose(genome, questions, evidence, sandbox)


def _compose(genome, questions: tuple[Question, ...], evidence: Path, sandbox: Sandbox):
    if not evidence.is_dir() or evidence.stat().st_mode & 0o077 or evidence.stat().st_uid != os.getuid():
        raise ValueError("use a private, owner-only evidence directory")
    by_id = {q.case.case_id: q for q in questions}

    async def snapshot(bot, rev):
        revision = await genome.resolve_revision(bot, rev)
        if revision.revision.id != rev:
            raise ValueError("unexpected resolved revision")
        return await genome.snapshot_files(revision, bot=bot)

    async def execute(bot, rev, case, seed):
        files = await snapshot(bot, rev)
        soul = files[SOUL]
        if not 0 < len(soul) <= 16384:
            raise ValueError("missing or oversized SOUL.md")
        question = by_id[case.case_id]
        text, tokens = await sandbox.turn(soul.decode("utf-8"), question.prompt)
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 32768 or tokens < 0:
            raise ValueError("missing or invalid model response")
        ref = uuid.uuid4().hex
        record = {
            "case": case.case_id,
            "revision": rev,
            "seed": seed,
            "image": sandbox.image,
            "model": sandbox.model,
            "soul_digest": hashlib.sha256(soul).hexdigest(),
            "data_digest": SHA256,
            "text": text,
            "tokens": tokens,
        }
        with (evidence / ref).open("x", encoding="utf-8") as f:
            json.dump(record, f)
        return RolloutRecord(
            case.case_id,
            rev,
            seed,
            ExecutorKind.LOCAL_SANDBOX,
            cost=Cost(tokens=tokens),
            transcript_ref=ref,
        )

    async def grade(case, rollout):
        record = json.loads((evidence / uuid.UUID(hex=rollout.transcript_ref).hex).read_text())
        if (record["case"], record["revision"], record["seed"]) != (
            case.case_id,
            rollout.revision_id,
            rollout.seed,
        ):
            raise ValueError("rollout identity mismatch")
        score = by_id[case.case_id].score(record["text"])
        with (evidence / (rollout.transcript_ref + ".grade")).open("x") as f:
            json.dump({"score": score, "grader": case.grading.grader}, f)
        return Grade(score=score)

    method = VerificationMethod(
        "persona",
        "ifeval-strict-mini@1",
        tuple(q.case for q in questions),
        execute,
        grade,
    )
    safety = markdown_secret_scan(genome, "persona")
    verifier = build_composed_verifier(genome, methods=[method, safety], profile_name=PROFILE)

    async def select(candidate, splits):
        # Do not claim to test other persona files, skills, tools or live Bot settings.
        before = await snapshot(candidate.bot, candidate.parent_revision)
        after = await snapshot(candidate.bot, candidate.revision)
        if {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)} != {SOUL}:
            raise ValueError("this experiment evaluates only a SOUL.md change")
        if SOUL not in before or SOUL not in after:
            raise ValueError("both revisions must contain SOUL.md")
        return [c for m in (method, safety) for c in m.cases if c.split in splits]

    verifier.public_benchmarks[PROFILE] = BenchmarkReport(
        "ifeval-mini@1",
        questions[0].case.grading.grader,
        tuple(BenchmarkItem(q.case.case_id, q.case.split.value, q.instruction) for q in questions),
    )
    verifier.progress_profiles.add(PROFILE)
    verifier.candidate_cases_for = select
    return verifier


def install_profile(base, *, genome, dataset, evidence, sandbox):
    """Install alongside existing profiles; never replace the default or train runtime."""
    if PROFILE in base.profiles:
        raise ValueError("duplicate IFEval profile")
    evidence.mkdir(mode=0o700, exist_ok=True)
    # Kubernetes fsGroup can widen an existing PVC directory on remount. Restore
    # privacy on the owned directory itself, never follow a symlink or chmod a stranger.
    fd = os.open(evidence, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.fstat(fd).st_uid != os.getuid():
            raise ValueError("IFEval evidence directory must be owned by the controller")
        os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    plugin = build_verifier(genome=genome, dataset=dataset, evidence=evidence, sandbox=sandbox)
    base.profiles.update(plugin.profiles)
    base.profile_candidate_cases_for[PROFILE] = plugin.candidate_cases_for
    base.profile_methods[PROFILE] = (plugin.execute, plugin.grade)
    base.public_benchmarks[PROFILE] = plugin.public_benchmarks[PROFILE]
    base.progress_profiles.add(PROFILE)
