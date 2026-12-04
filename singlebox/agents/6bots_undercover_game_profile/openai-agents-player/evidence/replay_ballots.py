"""Replay paired synthetic ballots against the current player and an optional prior checkout."""

import argparse
import asyncio
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

from agents import set_tracing_disabled
from openai import AsyncOpenAI

PLAYER_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLAYER_DIR))
from player import AgentsPlayer, parse_task


def cases():
    """Within each pair change only the stated card or earlier speaker attribution."""
    for swapped in (False, True):
        first, second = (2, 1) if swapped else (1, 2)
        yield ("prior-round", swapped, "手摇扇", (1, 2, 3), False, [
            (1, "regular", {first: "我手里这件每次非得插好插头才转得起来。",
                            second: "我手里的这件每次转动都全靠手腕使劲。", 3: "走到哪儿都能随身带着。"}),
            (2, "regular", {1: "我这件从没插过电也一直能转。", 2: "我这件从没插过电也一直能转。",
                            3: "天气热时我会把它放进包里。"})], first)
        yield ("own-card", swapped, "钢笔" if swapped else "铅笔", (1, 2), False, [
            (1, "regular", {1: "写错时我用橡皮一擦就干净。", 2: "写错时我常把没干的墨水蹭到手上。"})], 1 if swapped else 2)
        yield ("pk", swapped, "手摇电筒", (2, 3), True, [
            (1, "regular", {1: "我这件只能在岸上用。"}),
            (2, "regular", {1: "我这件只能在水下用。", 2 if not swapped else 3: "我这一件每回都得先装上两节电池。",
                            3 if not swapped else 2: "我抽屉里这件从来都是摇一摇就行。"}),
            (2, "pk", {2: "我这件从来没装过电池。", 3: "我这件从来没装过电池。"})],
               3 if swapped else 2)
        yield ("own-card-clock", swapped, "电子表" if swapped else "沙漏", (1, 3), False, [
            (1, "regular", {1: "我翻个面，细粒就又从上面往下落。", 3: "我取出电池，上面的数字就消失了。"})],
               1 if swapped else 3)
    yield ("empty-regular", False, "雨伞", (1, 2), False, [], None)
    yield ("empty-pk", False, "雨伞", (2,), True, [], 2)


def envelope(card, choices, pk, rounds):
    history = [{"round": n, "stage": stage, "speeches": [
        {"seat": i, "text": text} for i, text in sorted(lines.items())
    ]} for n, stage, lines in rounds]
    number = rounds[-1][0] if rounds else 1
    public = json.dumps({"round": number, "history": history}, ensure_ascii=False)
    targets = "、".join(f"{i}号" for i in choices)
    return (f"[State Machine Task]\nnode_id: vote_4\ndisplay_name: 4号投票\n\n[Input]\n{public}\n\n"
            "[Upstream Outputs]\n[vote_start]\n投票开始，请大家投出一票，等待主持人公布结果。\n\n"
            f"[Instruction]\n第 {number} 轮{' PK' if pk else ''}投票。只交票面。\n"
            f"你是 4 号，词是【{card}】。\n可以投：{targets}；不能投自己。")


def previous(path):
    spec = importlib.util.spec_from_file_location("previous_player", path / "player.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


async def replay(args):
    set_tracing_disabled(True)
    async with AsyncOpenAI(max_retries=1, timeout=45) as client:
        # Construct a fresh player per case so neither arm can carry previous answers.
        players = [("current", lambda: AgentsPlayer(client, args.model, args.model_api), parse_task)]
        if args.compare_player_dir:
            baseline = previous(args.compare_player_dir)
            players.append(("baseline", lambda: baseline.AgentsPlayer(client, args.model), baseline.parse_task))
        for index, (name, swapped, card, choices, pk, rounds, expected) in enumerate(cases()):
            text = envelope(card, choices, pk, rounds)
            for label, factory, parse in players[::1 if index % 2 else -1]:
                events = []
                started = time.monotonic()
                row = {"case": name, "swapped": swapped, "player": label,
                       "model": args.model, "model_api": args.model_api if label == "current" else "responses",
                       "input_sha256": hashlib.sha256(text.encode()).hexdigest(),
                       "expected": "我弃权" if expected is None else f"我投{expected}号"}
                try:
                    task = replace(parse(text), deadline=started + 180)
                    vote = factory()(task, "replay:00000001",
                                     lambda event, **fields: events.append({"event": event, **fields}))
                    row["vote"] = await asyncio.wait_for(vote, timeout=180)
                except Exception as error:
                    row["error"] = type(error).__name__
                row.update(matches=row.get("vote") == row["expected"], seconds=round(time.monotonic() - started, 3),
                           events=events)
                print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", "gpt-6-luna"))
    parser.add_argument("--model-api", choices=("responses", "chat-completions"),
                        default=os.environ.get("OPENAI_MODEL_API", "responses"))
    parser.add_argument("--compare-player-dir", type=Path,
                        help="Also replay the pre-evidence Responses player from this directory")
    asyncio.run(replay(parser.parse_args()))
