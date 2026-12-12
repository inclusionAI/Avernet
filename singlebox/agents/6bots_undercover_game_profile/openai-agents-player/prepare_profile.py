"""Prepare Singlebox profiles that keep the original Bot identities and gateway ports."""

import argparse
import json
from pathlib import Path


def write_profile(output: Path, original: Path, manifest: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    for bot in manifest["bots"]:
        source = original / bot["source"]
        link = output / bot["source"]
        if link.is_symlink() and link.resolve() == source:
            continue
        link.symlink_to(source, target_is_directory=True)
    target = output / "bots.json"
    pending = output / "bots.json.tmp"
    pending.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    pending.replace(target)


def prepare(output: Path, separate_referee: bool = False, *, xiaoman_only: bool = False) -> None:
    original = Path(__file__).resolve().parent.parent
    manifest = json.loads((original / "bots.json").read_text(encoding="utf-8"))
    bots = manifest["bots"]
    matches = [index for index, bot in enumerate(bots) if bot["source"] == "player-xiaoman"]
    if len(matches) != 1:
        raise ValueError("Expected exactly one player-xiaoman in the source profile")
    slot = matches[0]
    if xiaoman_only:
        if separate_referee:
            raise ValueError("Choose either a single-seat handoff or separate referee routing")
        write_profile(output / "xiaoman-only", original, {
            **manifest, "port_start": manifest["port_start"] + slot * manifest["port_step"],
            "bots": [bots[slot]],
        })
        return
    # Singlebox calculates each port from its index. Preserve the gap at Xiaoman's port.
    first_player = 0
    if separate_referee:
        if not slot or bots[0]["source"] != "referee":
            raise ValueError("Expected the referee in the first slot")
        write_profile(output / "referee-only", original, {**manifest, "bots": bots[:1]})
        first_player = 1
    write_profile(output / "before-xiaoman", original, {
        **manifest, "port_start": manifest["port_start"] + first_player * manifest["port_step"],
        "bots": bots[first_player:slot],
    })
    after_port = manifest["port_start"] + (slot + 1) * manifest["port_step"]
    write_profile(output / "after-xiaoman", original, {
        **manifest, "port_start": after_port, "bots": bots[slot + 1 :],
    })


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
