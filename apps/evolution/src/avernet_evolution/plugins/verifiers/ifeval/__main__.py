"""Local experiment with read-only exports; intentionally has no Bot or delivery credentials."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from avernet_genome.models import BotRef

from ....core.evolution_verify import CandidateRef
from ....core.evolution_verify.codec import verdict_to_json
from . import PROFILE, SOUL, Sandbox, build_verifier


class Exports:
    def __init__(self, *files: bytes):
        self.snapshots = {"sha256:" + hashlib.sha256(f).hexdigest(): {SOUL: f} for f in files}

    async def resolve_revision(self, bot, rev):
        if rev not in self.snapshots:
            raise ValueError("unknown local snapshot")
        return SimpleNamespace(revision=SimpleNamespace(id=rev))

    async def snapshot_files(self, revision, *, bot):
        return self.snapshots[revision.revision.id]


async def run(args):
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    genome = Exports(args.parent.read_bytes(), args.candidate.read_bytes())
    if len(genome.snapshots) != 2:
        raise ValueError("use two distinct SOUL exports")
    parent, candidate = genome.snapshots
    bot = BotRef("local", "lab", "lab", "openclaw", "personal")
    verifier = build_verifier(
        genome=genome,
        dataset=args.dataset,
        evidence=args.output,
        sandbox=Sandbox(args.image, args.network, args.model),
    )
    await verifier.verify(
        CandidateRef("experiment", bot.owner_id, bot.bot_id, candidate, parent, "lab", bot),
        PROFILE,
    )
    verdict = await verifier.settle("experiment", PROFILE, run_id="lab")
    report = json.loads(verdict_to_json(verdict))
    (args.output / "verdict.json").write_text(json.dumps(report, indent=2))
    print(json.dumps({"status": report["status"], "report": str(args.output / "verdict.json")}))
    # Infrastructure failure must not masquerade as a completed benchmark.
    return int(any(reason.startswith("evaluation failed:") for reason in verdict.reasons))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("parent", "candidate", "dataset", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    for name in ("image", "model", "network"):
        parser.add_argument("--" + name, required=True)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
