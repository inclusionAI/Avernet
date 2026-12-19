"""Trusted CI fixtures for the two-pass model-image protocol; does not call a model or ARCA."""

import argparse
import base64
import hashlib
import json
import sys
from pathlib import Path
from uuid import uuid4

from avernet_genome.patch_models import GenomePatch

from avernet_evolution.evaluation_wire import EvaluationInput, validated_score
from avernet_evolution.smoke_profiles import CASES, MEETING, parent_evidence

from .model_turn import Turn
from .persona_probe import fixture


def job_for(stage):
    job = fixture(stage, uuid4().hex)
    job.update(
        profile=MEETING,
        text="---\nname: meeting-actions-local\ndescription: Meeting actions\n---\n# Actions\n",
        ref="examples/meeting-llm@1.0.0" if stage == "strategy" else "examples/meeting-ifeval@1.0.0",
    )
    if stage == "candidate":
        job["text"] += "\n## 会议交接示例\n\n输入：周五交接。输出：负责人未提供。\n"
    job["revision"] = "sha256:" + hashlib.sha256(job["text"].encode()).hexdigest()
    if stage != "strategy":
        job["evaluation"].update(evaluator=job["ref"], revision_id=job["revision"], case_id=CASES[0])
    return job


def continuation(job, result):
    if set(result) != {"model_request"}:
        raise ValueError("missing model request")
    turn = Turn.model_validate(result["model_request"])
    if not any(job["text"] in message.content for message in turn.messages):
        raise ValueError("missing revision projection")
    answer = {
        "strategy": "输入：周五交接。输出：负责人未提供。",
        "parent": "bad, format",
        "candidate": '"good"',
    }[job["stage"]]
    return job | {
        "model_reply": {"request": turn.digest(), "model": "fixture", "text": answer, "cost_ceiling": 0}
    }


def verify(job, result):
    if job["stage"] == "strategy":
        patch = GenomePatch.model_validate(result["patch"])
        [op] = patch.ops
        if (
            patch.base != job["revision"]
            or patch.evidence != list(parent_evidence(job["run_id"], MEETING))
            or op.op != "skill.update"
            or op.name != "meeting-actions-local"
            or not op.file_diffs
            or [d.path for d in op.file_diffs] != ["SKILL.md"]
            or "周五交接" not in op.file_diffs[0].diff
        ):
            raise ValueError("unexpected meeting candidate")
    elif validated_score(
        EvaluationInput.model_validate(job["evaluation"]), json.dumps(result).encode()
    ) != int(job["stage"] == "candidate"):
        raise ValueError("unexpected strict score")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["input", "continue", "check"])
    cli.add_argument("--stage", choices=["parent", "strategy", "candidate"])
    cli.add_argument("--job")
    cli.add_argument("--result", type=Path)
    args = cli.parse_args()
    if args.action == "input":
        job = job_for(args.stage)
    else:
        job = json.loads(base64.b64decode(args.job, validate=True))
        with args.result.open("rb") as stream:
            raw = stream.read(60001)
        if len(raw) > 60000:
            sys.exit("oversized result")
        result = json.loads(raw)
        if args.action == "check":
            verify(job, result)
            return
        job = continuation(job, result)
    print(base64.b64encode(json.dumps(job).encode()).decode())


if __name__ == "__main__":
    main()
