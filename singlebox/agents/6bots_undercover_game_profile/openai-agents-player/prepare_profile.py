"""Prepare Singlebox profiles that keep the original Bot identities and gateway ports."""

import argparse
import json
from pathlib import Path


def prepare(output: Path, separate_referee=False, *, xiaoman_only=False, manifest=None):
    original = Path(__file__).resolve().parent.parent
    if manifest is None:
        manifest = json.loads((original / "bots.json").read_text(encoding="utf-8"))
    bots = manifest["bots"]
    slot, = (i for i, bot in enumerate(bots) if bot["source"] == "player-xiaoman")

    def subset(name, start, end=None):
        directory = output / name
        directory.mkdir(parents=True, exist_ok=True)
        for bot in bots[start:end]:
            link = directory / bot["source"]
            source = original / bot["source"]
            if not link.is_symlink() or link.resolve() != source:
                link.symlink_to(source, target_is_directory=True)
        # Preserve the seat offsets Singlebox uses to assign ports.
        port = manifest["port_start"] + start * manifest["port_step"]
        data = {**manifest, "port_start": port, "bots": bots[start:end]}
        pending = directory / "bots.json.tmp"
        pending.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(directory / "bots.json")
        return port

    if xiaoman_only:
        if separate_referee:
            raise ValueError("Choose either a single-seat handoff or separate referee routing")
        return subset("xiaoman-only", slot, slot + 1)
    if separate_referee:
        if not slot or bots[0]["source"] != "referee":
            raise ValueError("Expected the referee in the first slot")
        subset("referee-only", 0, 1)
    subset("before-xiaoman", int(separate_referee), slot)
    subset("after-xiaoman", slot + 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--xiaoman-only", action="store_true",
                      help="Prepare only the original Xiaoman seat to stop or restore it on a running table")
    mode.add_argument("--separate-referee", action="store_true",
                      help="Give the original referee a separate provider URL while preserving every Bot port")
    args = parser.parse_args()
    prepare(args.output.resolve(), args.separate_referee, xiaoman_only=args.xiaoman_only)
