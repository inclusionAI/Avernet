"""Exercise the real referee renderer and parsers, including negative controls."""

import json
import sys

import pytest

from scripts.replay import load_referee, replay, sample_state, score


def test_referee_import_restores_process_settings():
    lock_module = sys.modules.get("fcntl")
    no_bytecode = sys.dont_write_bytecode
    load_referee()
    assert sys.dont_write_bytecode == no_bytecode
    if sys.platform == "win32":
        assert sys.modules.get("fcntl") is lock_module


async def test_replay_reports_only_final_outcomes_and_counts_retries():
    report = await replay()
    assert report["mode"] == "offline_nodes_dummy_lm"
    assert report["completed_games"] == 0
    assert report["totals"] == {
        "overlength": 0,
        "leaks": 0,
        "valid_votes": 2,
        "abstentions": 1,
        "invalid_votes": 0,
        "speech_retries": 2,
        "vote_retries": 2,
    }
    assert report["cases"]["pk"]["valid_votes"] == 1
    assert report["cases"]["no_descriptions"]["abstentions"] == 1
    serialized = json.dumps(report, ensure_ascii=False)
    for private_text in ["折叠伞", "遮阳帽", "我投", "我弃权", "天气有变", "玩家"]:
        assert private_text not in serialized


@pytest.mark.parametrize(
    ("speech", "vote", "long", "leak"),
    [
        ("长" * 26, "我投2号", 1, 0),
        ("可以折叠。", "我弃权", 0, 1),
        ("折起来，伞能叠。", "我投3号", 0, 1),
        ("遮阳帽" + "长" * 23, "我投4号，因为可疑。", 1, 1),
    ],
)
def test_negative_controls_include_illegal_pk_votes(speech, vote, long, leak):
    row = score(load_referee(), sample_state(pk=True), speech, vote)
    assert row["overlength"] == long
    assert row["leaks"] == leak
    assert row["invalid_votes"] == 1
    assert row["valid_votes"] == row["abstentions"] == 0
