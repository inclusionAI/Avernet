"""Shared synthetic fixtures for offline Google ADK player tests."""

from __future__ import annotations

import json

import pytest


def node_prompt(node_id: str, instruction: str, input_data: dict | None = None, upstream: str = ""):
    payload = json.dumps(input_data or {"history": []}, ensure_ascii=False)
    return (
        f"[State Machine Task]\n"
        f"node_id: {node_id}\n\n"
        f"[Input]\n{payload}\n\n"
        f"[Upstream Outputs]\n{upstream or '(none)'}\n\n"
        f"[Instruction]\n{instruction}"
    )


def bcs_wrap(content: str) -> str:
    return f"[BCS Group Context]\ngroup_id: g1\n\n[消息内容]\n{content}"


@pytest.fixture
def sample_speech_prompt() -> str:
    return bcs_wrap(
        node_prompt(
            "speak_2",
            "你是2号，你的词是【雨伞】。第1轮发言。输出一句话，不超过25字，不泄词，不下定义。",
            {"round": 1, "history": []},
            "1号: 天气变化时经常用到。",
        )
    )


@pytest.fixture
def sample_vote_prompt() -> str:
    return bcs_wrap(
        node_prompt(
            "vote_2",
            "你是2号，词是【雨伞】。可以投：1号、3号；不能投自己。"
            "仅据公开发言，选择相对最可疑的合法候选。",
            {
                "alive": ["1号 玩家1", "2号 玩家2", "3号 玩家3"],
                "history": [
                    {
                        "round": 1,
                        "speeches": {"1": "下雨会带着。", "3": "放在枕头边。"},
                    }
                ],
            },
            "UPSTREAM_SHOULD_NOT_BE_SHOWN",
        )
    )
