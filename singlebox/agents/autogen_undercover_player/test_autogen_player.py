#!/usr/bin/env python3
"""
Unit tests for AutoGen Undercover Player (`autogen_player.py`) cross-verified directly
against the real referee script (`referee/skills/undercover-game-referee/scripts/undercover.py`).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from autogen_player import (
    VOTE_START_ECHO,
    AutoGenUndercoverPlayer,
    check_speech_violation,
    normalize_vote_output,
    parse_task_spec,
)

# Load real referee script directly (without modifying it) for contract parity verification
REFEREE_SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "6bots_undercover_game_profile"
    / "referee"
    / "skills"
    / "undercover-game-referee"
    / "scripts"
    / "undercover.py"
)
_spec = importlib.util.spec_from_file_location("undercover_referee", REFEREE_SCRIPT)
assert _spec and _spec.loader
undercover_referee = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(undercover_referee)


class ScriptedBackend:
    """Deterministic fake backend returning queued LLM outputs to test guardrail & retry paths."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str]] = []

    async def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        return self.responses.pop(0)


def _sample_referee_state(pk: bool = False) -> dict:
    seats = [
        {"seat": i, "kind": "bot", "binding": f"p{i}", "bot_uuid": f"bot-{i}", "display": f"玩家{i}", "word": "牛奶" if i != 4 else "豆浆", "alive": True}
        for i in range(1, 7)
    ]
    return {
        "version": 6,
        "round": 1,
        "phase": "PK_VOTE_RUNNING" if pk else "VOTE_RUNNING",
        "words": {"civilian": "牛奶", "undercover": "豆浆"},
        "seats": seats,
        "rounds": [{"round": 1, "order": [1, 2, 3, 4, 5, 6], "pk": {"order": [2, 4]} if pk else None}],
    }


@pytest.mark.asyncio
async def test_vote_start_verbatim_echo() -> None:
    backend = ScriptedBackend([])
    player = AutoGenUndercoverPlayer(backend=backend)
    prompt = (
        "【投票预备确认】主持人已经提交本轮投票。请原样输出下面这一句开场白：\n"
        "投票开始，请大家投出一票，等待主持人公布结果。\n"
        "只输出这句话，不加称呼、解释、引号或表情。"
    )
    out = await player.handle_message("grp-1:s1", prompt, {})
    assert out == VOTE_START_ECHO
    assert len(backend.calls) == 0


@pytest.mark.asyncio
async def test_speech_retry_on_word_leak_and_overlength() -> None:
    backend = ScriptedBackend(
        [
            "早上我最喜欢喝一杯热牛奶配面包。",  # leaks exact word 牛奶
            "每天清晨刚起床的时候，家里餐桌上总少不了这一杯白色的温热饮品，闻着就很舒服。",  # >25 chars
            "清晨餐桌旁常伴着面包出现的白色温热饮品。",  # compliant (19 chars, 0 leak)
        ]
    )
    player = AutoGenUndercoverPlayer(backend=backend, max_retries=2)
    prompt = (
        "你是 3 号，你的词是【牛奶】。第 1 轮发言。\n"
        "输出一句话，不超过 25 字，描述你的词。\n"
        "禁止出现：牛奶、牛+奶。\n"
        "只输出这句话：没有编号、引号、JSON、前缀、解释。"
    )
    out = await player.handle_message("grp-1:s1", prompt, {})
    assert out == "清晨餐桌旁常伴着面包出现的白色温热饮品。"
    assert len(backend.calls) == 3

    # Verify with real referee check_text!
    state = _sample_referee_state()
    display, violation = undercover_referee.check_text(state, 3, out, 25)
    assert violation is None
    assert display == out


@pytest.mark.asyncio
async def test_vote_retry_rejects_self_vote_and_parses_in_real_referee() -> None:
    backend = ScriptedBackend(
        [
            "我觉得 3 号可疑，所以我投3号。",  # illegal self-vote
            "我投4号",
        ]
    )
    player = AutoGenUndercoverPlayer(backend=backend, max_retries=2)
    prompt = (
        "第 1 轮投票。只输出「我投N号」（阿拉伯数字）或「我弃权」，不超过 10 字，不写理由、解释或前缀。\n"
        "你是 3 号，词是【牛奶】。全场：1号 玩家1、2号 玩家2、3号 玩家3、4号 玩家4、5号 玩家5、6号 玩家6。\n"
        "可以投：1号、2号、4号、5号、6号；不能投自己。\n"
    )
    out = await player.handle_message("grp-1:s1", prompt, {})
    assert out == "我投4号"

    # Cross-check with real referee parse_vote!
    state = _sample_referee_state(pk=False)
    target, note = undercover_referee.parse_vote(state, 3, out)
    assert target == 4 and note is None


@pytest.mark.asyncio
async def test_pk_vote_forbids_abstain_and_non_candidates() -> None:
    backend = ScriptedBackend(
        [
            "我弃权",  # forbidden in PK
            "我投5号",  # not in PK candidates [2, 4]
            "我投4号",  # valid PK candidate
        ]
    )
    player = AutoGenUndercoverPlayer(backend=backend, max_retries=2)
    prompt = (
        "第 1 轮PK 投票。只输出「我投N号」（阿拉伯数字），禁止弃权，不超过 10 字，不写理由、解释或前缀。\n"
        "你是 3 号，词是【牛奶】。全场：1号 玩家1、2号 玩家2、3号 玩家3、4号 玩家4、5号 玩家5、6号 玩家6。\n"
        "可以投：2号、4号；不能投自己。\n"
        "PK 必须从合法候选中选一位，不能弃权。"
    )
    out = await player.handle_message("grp-1:s1", prompt, {})
    assert out == "我投4号"

    state = _sample_referee_state(pk=True)
    target, note = undercover_referee.parse_vote(state, 3, out)
    assert target == 4 and note is None


def test_scattered_char_and_bigram_leak_detection() -> None:
    assert check_speech_violation("超市里买的矿泉真好喝", "矿泉水", 25) is not None  # bigram 矿泉
    assert check_speech_violation("矿石边上的泉眼流出清澈的水", "矿泉水", 25) is not None  # scattered 矿+泉+水
    assert check_speech_violation("出门爬山背包侧兜里常塞一瓶透明解渴的。", "矿泉水", 25) is None
