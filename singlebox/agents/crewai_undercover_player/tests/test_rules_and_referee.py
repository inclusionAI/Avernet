"""Contract tests aligning player rules & parser directly with unmodified undercover.py."""

from __future__ import annotations

from types import ModuleType

import pytest
import yaml
from conftest import ScriptedCrewLLM, make_referee_state, wrap_state_machine_task

from crewai_undercover_player.parser import (
    SessionMemoryStore,
    SpeechTask,
    VoteStartTask,
    VoteTask,
    parse_task,
)
from crewai_undercover_player.player import CrewAIUndercoverPlayer
from crewai_undercover_player.rules import (
    VOTE_START_EXACT_TEXT,
    fallback_speech,
    fallback_vote,
    parse_strict_vote,
    validate_eulogy,
    validate_speech,
)


def test_speech_unicode_length_boundaries_24_25_26(referee_module: ModuleType) -> None:
    """24 and 25 Unicode chars pass both our validator and undercover.check_text; 26 fails both."""
    state = make_referee_state()
    text_24 = "下" * 24
    text_25 = "下" * 25
    text_26 = "下" * 26
    emoji_25 = "🌧" * 5 + "生活画面感很强日常挺常见" + "啊" * 8
    assert len(emoji_25) == 25

    for candidate in (text_24, text_25, emoji_25):
        local = validate_speech(candidate, own_word="咖啡", max_chars=25)
        _, ref_reason = referee_module.check_text(state, 2, candidate, 25)
        assert local.valid is True
        assert ref_reason is None

    local_26 = validate_speech(text_26, own_word="咖啡", max_chars=25)
    _, ref_reason_26 = referee_module.check_text(state, 2, text_26, 25)
    assert local_26.valid is False
    assert "25" in local_26.reason
    assert ref_reason_26 is not None and "25" in ref_reason_26


@pytest.mark.parametrize(
    ("word", "text"),
    [
        ("咖啡", "早上喝一杯咖啡特别提神。"),
        ("笔记本", "我桌上的笔记写满了字。"),
        ("笔记本", "记本里的东西都挺私密。"),
        ("咖啡", "听起来带咖字，味儿偏啡色。"),
        ("雨伞", "下雨天撑伞走街上最舒服。"),
    ],
)
def test_word_leak_rules_match_referee_check_text(
    referee_module: ModuleType,
    word: str,
    text: str,
) -> None:
    """Exact word, consecutive bigrams, and split-char leaks are rejected by both layers."""
    state = make_referee_state()
    state["words"]["civilian"] = word
    state["seats"][1]["word"] = word

    local = validate_speech(text, own_word=word, max_chars=25)
    _, ref_reason = referee_module.check_text(state, 2, text, 25)
    assert local.valid is False
    assert ref_reason is not None


@pytest.mark.parametrize(
    ("ballot", "expected_valid", "expected_seat", "expected_abstain"),
    [
        ("我投3号", True, 3, False),
        ("我投1号", True, 1, False),
        ("我弃权", True, None, True),
        ("3", False, None, False),
        ("投3", False, None, False),
        ("我投第3号", False, None, False),
        ("我投三号", False, None, False),
        ("", False, None, False),
        ("   ", False, None, False),
        ("我投2号", False, None, False),  # self-vote forbidden
        ("我投6号", False, None, False),  # eliminated seat forbidden
        ("我投3号 因为他像卧底", False, None, False),  # extra reasoning forbidden
    ],
)
def test_strict_vote_parsing_regular_round(
    referee_module: ModuleType,
    ballot: str,
    expected_valid: bool,
    expected_seat: int | None,
    expected_abstain: bool,
) -> None:
    """Strict vote rules accept ONLY '我投N号' or '我弃权', and match referee parse_vote."""
    state = make_referee_state(dead_seats={6})
    allowed = [1, 3, 4, 5]

    res = parse_strict_vote(ballot, own_seat=2, allowed_seats=allowed, allow_abstain=True)
    assert res.valid is expected_valid
    if expected_valid:
        assert res.target_seat == expected_seat
        assert res.abstain is expected_abstain
        ref_target, ref_note = referee_module.parse_vote(state, 2, res.text)
        if expected_abstain:
            assert ref_target is None and ref_note == "弃权"
        else:
            assert ref_target == expected_seat and ref_note is None


def test_pk_vote_rejects_abstain_and_non_pk_targets(referee_module: ModuleType) -> None:
    """During PK voting, abstain and non-PK alive seats are rejected by both layers."""
    state = make_referee_state(stage="pk", pk_order=[1, 3])
    pk_candidates = [1, 3]

    abstain_res = parse_strict_vote(
        "我弃权", own_seat=2, allowed_seats=pk_candidates, allow_abstain=False
    )
    assert abstain_res.valid is False
    ref_target, ref_note = referee_module.parse_vote(state, 2, "我弃权")
    assert ref_target is None and ref_note == "PK 禁止弃权"

    non_pk_res = parse_strict_vote(
        "我投4号", own_seat=2, allowed_seats=pk_candidates, allow_abstain=False
    )
    assert non_pk_res.valid is False
    ref_target_4, ref_note_4 = referee_module.parse_vote(state, 2, "我投4号")
    assert ref_target_4 is None and ref_note_4 == "投票目标不在 PK 名单"

    ok_res = parse_strict_vote(
        "我投3号", own_seat=2, allowed_seats=pk_candidates, allow_abstain=False
    )
    assert ok_res.valid is True
    assert referee_module.parse_vote(state, 2, ok_res.text) == (3, None)

    fb = fallback_vote(own_seat=2, allowed_seats=pk_candidates, allow_abstain=False)
    assert referee_module.parse_vote(state, 2, fb) == (1, None)


@pytest.mark.asyncio
async def test_real_referee_rendered_yaml_end_to_end(referee_module: ModuleType) -> None:
    """Parse real YAML instructions rendered by undercover.py and validate CrewAI replies."""
    state = make_referee_state()
    speak_yaml_str, _ = referee_module.render_speak_yaml(state)
    speak_doc = yaml.safe_load(speak_yaml_str)
    speak_node = speak_doc["runtime"]["state_machine"]["nodes"]["speak_2"]

    memory = SessionMemoryStore()
    speak_prompt = wrap_state_machine_task(
        node_id="speak_2",
        display_name=speak_node["display_name"],
        input_text="开局第 1 轮，共 6 人。",
        upstream_outputs=[("speak_1", "忙碌的时候常会顺手来一口。")],
        instruction=speak_node["instruction"],
    )
    parsed_speak = parse_task("grp-test:11223344", speak_prompt, memory)
    assert isinstance(parsed_speak, SpeechTask)
    assert parsed_speak.seat == 2
    assert parsed_speak.word == "咖啡"
    assert parsed_speak.max_chars == 25
    assert parsed_speak.bluntness == 4
    assert len(parsed_speak.upstream_speeches) == 1
    assert parsed_speak.upstream_speeches[0].node_id == "speak_1"

    llm = ScriptedCrewLLM(
        model="fake-crewai",
        responses=[
            {"speech": "熬夜赶工时闻见那股焦香味儿整个人才清醒。"},
            {"abstain": False, "target_seat": 3},
        ],
    )
    player = CrewAIUndercoverPlayer(llm=llm)

    speak_result = await player.handle_task(parsed_speak)
    _, speak_violation = referee_module.check_text(state, 2, speak_result.text, 25)
    assert speak_violation is None
    assert len(speak_result.text) <= 25

    # Now render real vote YAML (includes vote_start and vote_2)
    vote_yaml_str, _ = referee_module.render_vote_yaml(state)
    vote_doc = yaml.safe_load(vote_yaml_str)
    vote_start_node = vote_doc["runtime"]["state_machine"]["nodes"]["vote_start"]
    vote_2_node = vote_doc["runtime"]["state_machine"]["nodes"]["vote_2"]

    vote_start_prompt = wrap_state_machine_task(
        node_id="vote_start",
        display_name=vote_start_node["display_name"],
        input_text="第1轮公开发言汇总...",
        upstream_outputs=[],
        instruction=vote_start_node["instruction"],
    )
    parsed_start = parse_task("grp-test:11223344", vote_start_prompt, memory)
    assert isinstance(parsed_start, VoteStartTask)
    start_result = await player.handle_task(parsed_start)
    assert start_result.text == VOTE_START_EXACT_TEXT
    assert llm.call_count == 1  # vote_start must NOT invoke LLM

    vote_prompt = wrap_state_machine_task(
        node_id="vote_2",
        display_name=vote_2_node["display_name"],
        input_text="第1轮 3号 林工：「里面常加珍珠和椰果。」",
        upstream_outputs=[("vote_start", VOTE_START_EXACT_TEXT)],
        instruction=vote_2_node["instruction"],
    )
    parsed_vote = parse_task("grp-test:11223344", vote_prompt, memory)
    assert isinstance(parsed_vote, VoteTask)
    assert parsed_vote.seat == 2
    assert 2 not in parsed_vote.allowed_seats
    assert sorted(parsed_vote.allowed_seats) == [1, 3, 4, 5, 6]

    vote_result = await player.handle_task(parsed_vote)
    assert vote_result.text == "我投3号"
    assert referee_module.parse_vote(state, 2, vote_result.text) == (3, None)


def test_fallback_speech_and_eulogy_validation() -> None:
    """Fallback speech and eulogy validator enforce strict leak & length invariants."""
    fb = fallback_speech("生活", max_chars=25)
    assert validate_speech(fb, own_word="生活", max_chars=25).valid is True

    bad_eulogy = validate_eulogy("3号说的跟我理解的不一样，他肯定不是一伙的。", own_word="咖啡")
    assert bad_eulogy.valid is False
    ok_eulogy = validate_eulogy("我最不放心3号，『加珍珠』那句和大家完全不对路。", own_word="咖啡")
    assert ok_eulogy.valid is True
