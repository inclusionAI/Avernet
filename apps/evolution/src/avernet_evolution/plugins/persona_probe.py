"""Deployment-owned offline fixture for image CI and an explicit ARCA preflight (no Bot access)."""

import argparse
import base64
import hashlib
import json
import os
import time
from uuid import uuid4

import httpx
from avernet_genome.models import BotRef
from avernet_genome.patch_models import GenomePatch
from avernet_genome.text_edits import apply_edits

from avernet_evolution.evaluation_wire import EvaluationInput, validated_score

from .arca_agent import Arca, origin, tls_verify, unique

TEXT = "## Notes\nKeep this text.\n"
TITLE = "# Persona\n\n"


def fixture(stage, run):
    text = (TITLE if stage == "candidate" else "") + TEXT
    revision = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    ref = "examples/add-persona-heading@1.0.0" if stage == "strategy" else "examples/persona-heading@1.0.0"
    job = {"stage": stage, "run_id": run, "text": text, "revision": revision, "ref": ref}
    if stage != "strategy":
        job["evaluation"] = EvaluationInput(
            assignment_id=uuid4().hex,
            evaluator=ref,
            bot=BotRef("probe", "probe", "probe", "openclaw", "personal"),
            revision_id=revision,
            case_id="persona-heading",
            seed=1,
        ).model_dump(mode="json")
    return job


def verify(job, record):
    if job["stage"] == "strategy":
        if set(record) != {"patch"}:
            raise ValueError("unexpected strategy result fields")
        patch = GenomePatch.model_validate(record["patch"])
        [op] = patch.ops
        if (
            patch.base != job["revision"]
            or patch.evidence != [f"eval:{job['run_id']}_parent"]
            or op.op != "file.edit"
            or op.target != "persona/SOUL.md"
            or apply_edits(TEXT, op.edits) != TITLE + TEXT
        ):
            raise ValueError("unexpected smoke patch")
    elif validated_score(
        EvaluationInput.model_validate(job["evaluation"]), json.dumps(record).encode()
    ) != int(job["stage"] == "candidate"):
        raise ValueError("unexpected score")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=["input", "check", "arca"])
    cli.add_argument("--stage", choices=["parent", "candidate", "strategy"])
    cli.add_argument("--job")
    cli.add_argument("--result")
    args = cli.parse_args()
    if args.action == "input":
        if not args.stage:
            cli.error("--stage required")
        print(base64.b64encode(json.dumps(fixture(args.stage, uuid4().hex)).encode()).decode())
        return
    if args.action == "check":
        if not args.job or not args.result:
            cli.error("--job (encoded) and --result (JSON file) required")
        with open(args.result, "rb") as f:
            raw = f.read(60001)
        if len(raw) > 60000:
            raise ValueError("oversized plugin output")
        verify(
            json.loads(base64.b64decode(args.job, validate=True)), json.loads(raw, object_pairs_hook=unique)
        )
        return
    tenant = os.environ["ARCA_TENANT_ID"]
    rid = uuid4().hex
    with httpx.Client(
        base_url=origin(os.environ["ARCA_BASE_URL"]),
        verify=tls_verify(),
        trust_env=False,
        follow_redirects=False,
        headers={"x-agent-sandbox-api-key": os.environ["ARCA_API_KEY"], "x-agent-sandbox-tenant-id": tenant},
    ) as client:
        provider = Arca(
            client, tenant, os.environ["RSI_TEMPLATE_ID"], int(os.environ["RSI_TEMPLATE_VERSION"])
        )
        print(f"synthetic probe run={rid}", flush=True)
        for stage in ["parent", "strategy", "candidate"]:
            job = fixture(stage, rid)
            image = os.environ["STRATEGY_IMAGE" if stage == "strategy" else "EVALUATOR_IMAGE"]
            result = provider.execute({"job": job, "image": image, "deadline": time.time() + 120, "run": rid})
            verify(job, result["result"])
            print(f"stage={stage} sandbox={result['sandbox']} cleanup=destroyed fixture=passed", flush=True)


if __name__ == "__main__":
    main()
