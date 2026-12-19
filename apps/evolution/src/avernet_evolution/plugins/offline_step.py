"""One offline image invocation. No host credential, callback URL or arbitrary file path."""

import asyncio
import base64
import json
import os
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

from avernet_genome.mutation_scope import FrozenMutationScope

from avernet_evolution.core.evolution_strategy import StaticRevision, build_context
from avernet_evolution.core.evolution_strategy.image_manifest import StrategyImageManifest
from avernet_evolution.evaluation_release import EvaluationImageManifest
from avernet_evolution.evaluation_wire import EvaluationInput
from avernet_evolution.smoke_profiles import MEETING, PERSONA, SKILL, SOUL

from .entrypoint import image_strategy
from .evaluation_worker import evaluate
from .model_turn import SandboxModels, TurnNeeded, models
from .mount_step import execute_mounted


async def execute(job):
    if job.get("io_mode") == "mount_v1":
        return await execute_mounted(job)
    profile = job.get("profile", PERSONA)
    if profile == "clawevolve-delegate@1":
        manifest = StrategyImageManifest.model_validate_json(
            Path(os.environ["EVOLUTION_STRATEGY_MANIFEST"]).read_bytes()
        )
        if (
            job["stage"] != "strategy"
            or manifest.ref != job["ref"]
            or manifest.ref
            not in (
                "clawevolve/bot-evolution@2.1.1",
                "clawevolve/bot-evolution@2.1.2",
            )
            or manifest.needs
        ):
            raise ValueError("unsupported delegated assignment")
        ctx = build_context(
            parent=StaticRevision(id=job["run_id"], seq="1", files={}),
            run_id=job["run_id"],
            params=job,
            granted=[],
        )
        result = await image_strategy(manifest)[manifest.ref]().run(ctx)
        if result.summary != job["task_id"]:
            raise ValueError("mismatched delegated task")
        return {"kind": "delegated", "task_id": result.summary}
    if profile not in (PERSONA, MEETING):
        raise ValueError("unknown profile")
    adapter = SandboxModels(job.get("model_reply"))
    token = models.set(adapter)
    try:
        return await _execute(job, profile == MEETING, adapter)
    except TurnNeeded as exc:
        if profile != MEETING or "model_reply" in job:
            raise ValueError("model request not granted") from None
        return {"model_request": exc.turn.model_dump()}
    finally:
        models.reset(token)


async def _execute(job, meeting, adapter):
    target = SKILL if meeting else SOUL
    needs = {"models@1": {}, "candidates@1": {}} if meeting else {"candidates@1": {}}
    if len(job["text"].encode()) > 16384:
        raise ValueError("oversized projection")
    if job["stage"] == "strategy":
        manifest = StrategyImageManifest.model_validate_json(
            Path(os.environ["EVOLUTION_STRATEGY_MANIFEST"]).read_bytes()
        )
        if manifest.ref != job["ref"] or manifest.needs != needs:
            raise ValueError("unsupported assignment")
        ctx = build_context(
            parent=StaticRevision(id=job["revision"], seq="1", files={target: job["text"]}),
            run_id=job["run_id"],
            granted=list(needs),
            models=adapter if meeting else None,
            mutation_scope=FrozenMutationScope(targets=(target,)),
        )
        await image_strategy(manifest)[manifest.ref]().run(ctx)
        submitted = list(ctx.candidates.submitted.values())
        if len(submitted) > 1:
            raise ValueError("smoke profile permits at most one candidate")
        return {"patch": submitted[0].patch.model_dump(mode="json", exclude_none=True) if submitted else None}
    if job["stage"] not in {"parent", "candidate"}:
        raise ValueError("unknown stage")
    manifest = EvaluationImageManifest.model_validate_json(
        Path(os.environ["EVOLUTION_EVALUATOR_MANIFEST"]).read_bytes()
    )
    assignment = EvaluationInput.model_validate(job["evaluation"])
    if (assignment.revision_id, assignment.evaluator) != (job["revision"], job["ref"]):
        raise ValueError("mismatched evaluation assignment")
    with TemporaryDirectory() as directory, chdir(directory):
        Path(target).parent.mkdir(parents=True)
        Path(target).write_bytes(job["text"].encode())
        Path(target).chmod(0o400)
        return await evaluate(manifest, assignment)


def main():
    raw = base64.b64decode(os.environ.pop("RSI_INPUT"), validate=True)
    if len(raw) > 65536:
        raise ValueError("oversized assignment")
    print(json.dumps(asyncio.run(execute(json.loads(raw))), allow_nan=False))


if __name__ == "__main__":
    main()
