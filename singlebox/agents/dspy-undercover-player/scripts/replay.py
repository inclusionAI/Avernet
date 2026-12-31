"""Offline node samples with the stock referee and DSPy Predict. No games or API calls."""

import asyncio
import json
import runpy
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import yaml
from dspy.utils import DummyLM

from dspy_player.engine import DSPyPlayer
from dspy_player.tasks import parse_task

REFEREE = (
    Path(__file__).resolve().parents[2]
    / "6bots_undercover_game_profile/referee/skills/undercover-game-referee/scripts/undercover.py"
)


def load_referee():
    # The stock script also imports four sibling modules. Keep that tree read-only.
    previous = sys.dont_write_bytecode
    # recovery.py imports fcntl at module scope. Rendering and parsing never use locks.
    # Do not emulate flock: any unexpected attempt to touch recovery state must fail.
    missing_fcntl = sys.platform == "win32" and "fcntl" not in sys.modules
    try:
        sys.dont_write_bytecode = True
        if missing_fcntl:
            sys.modules["fcntl"] = ModuleType("fcntl")
        return SimpleNamespace(**runpy.run_path(str(REFEREE)))
    finally:
        if missing_fcntl:
            del sys.modules["fcntl"]
        sys.dont_write_bytecode = previous


def sample_state(pk: bool) -> dict:
    words = {"civilian": "折叠伞", "undercover": "遮阳帽"}
    seats = [
        {
            "seat": n,
            "kind": "human" if n == 1 else "bot",
            "display": f"玩家{n}",
            "binding": f"seat{n}",
            "bot_uuid": f"bot-{n}",
            "word": words["undercover" if n == 4 else "civilian"],
            "alive": True,
        }
        for n in range(1, 7)
    ]
    record = {"round": 1, "order": list(range(1, 7)), "speeches": {}}
    if pk:
        record["pk"] = {"order": [2, 4], "speeches": {}}
    return {
        "referee_uuid": "referee",
        "human_actor_id": "human",
        "round": 1,
        "rounds": [record],
        "seats": seats,
        "words": words,
    }


def node_prompt(rendered: str, node_id: str, data: dict) -> str:
    nodes = yaml.safe_load(rendered)["runtime"]["state_machine"]["nodes"]
    node = nodes[node_id]
    return (
        f"[State Machine Task]\nnode_id: {node_id}\ndisplay_name: {node['display_name']}\n\n"
        f"[Input]\n{json.dumps(data, ensure_ascii=False)}\n\n[Upstream Outputs]\n(none)\n\n"
        f"[Instruction]\n{node['instruction']}"
    )


class ReplayLM(DummyLM):
    """Count model calls independently of DSPy's optional prompt history."""

    calls = 0

    async def acall(self, *args, **kwargs):
        self.calls += 1
        return await super().acall(*args, **kwargs)


async def predict(prompt: str, candidates: list[str]) -> tuple[str, int]:
    lm = ReplayLM([{"answer": text} for text in candidates])
    text = await DSPyPlayer(lm).answer(parse_task(prompt))
    if lm.calls < 1:
        raise RuntimeError("The node did not invoke the scripted DSPy model")
    return text, lm.calls - 1


def score(referee, state: dict, speech: str, vote: str) -> dict:
    limit = referee.SPEECH_MAX_CHARS
    display, _ = referee.check_text(state, 2, speech, limit)
    target, note = referee.parse_vote(state, 2, vote)
    accepted = target is not None and note is None and vote == f"我投{target}号"
    abstained = target is None and note == "弃权" and vote == "我弃权"
    return {
        "overlength": int(len(speech) > limit),
        "leaks": int(display != speech),
        "valid_votes": int(accepted),
        "abstentions": int(abstained),
        "invalid_votes": int(not (accepted or abstained)),
    }


async def replay() -> dict:
    referee = load_referee()
    # Each pair samples independent nodes. Only the final candidate reaches the referee.
    cases = [
        ("regular", ["长" * 26, "收起来能放进随身的包里。"], ["我投2号", "我投4号"]),
        ("pk", ["折叠起来很轻。", "天气有变时常常带上。"], ["我弃权", "我投4号"]),
        ("no_descriptions", ["出门前会看看要不要带。"], ["我弃权"]),
    ]
    results = {}
    for case, speeches, votes in cases:
        state = sample_state(case == "pk")
        data = {
            "game": "谁是卧底",
            "round": state["round"],
            "alive": [f"{s['seat']}号 {s['display']}" for s in state["seats"]],
            "history": [],
        }
        rendered, _ = referee.render_speak_yaml(state)
        speech, retries = await predict(node_prompt(rendered, "speak_2", data), speeches)
        data["phase"] = "PK 投票" if case == "pk" else "投票"
        if case != "no_descriptions":
            referee.current_stage(state)["speeches"] = {"4": {"display": "戴着挺轻便。"}}
            data["history"] = referee.public_history(state)
        rendered, _ = referee.render_vote_yaml(state)
        vote, vote_retries = await predict(node_prompt(rendered, "vote_2", data), votes)
        results[case] = {
            **score(referee, state, speech, vote),
            "speech_retries": retries,
            "vote_retries": vote_retries,
        }
    keys = results["regular"].keys()
    totals = {key: sum(row[key] for row in results.values()) for key in keys}
    return {
        "mode": "offline_nodes_dummy_lm",
        "completed_games": 0,
        "cases": results,
        "totals": totals,
    }


if __name__ == "__main__":
    report = asyncio.run(replay())
    print(json.dumps(report, indent=2))
    raise SystemExit(
        int(any(report["totals"][k] for k in ("overlength", "leaks", "invalid_votes")))
    )
