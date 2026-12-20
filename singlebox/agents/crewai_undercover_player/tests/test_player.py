"""Unit tests for CrewAI Agent config, context isolation, Pydantic retries, and fallbacks."""

from __future__ import annotations

from types import ModuleType

import pytest
from conftest import ScriptedCrewLLM, make_referee_state, wrap_state_machine_task

from crewai_undercover_player.config import load_config
from crewai_undercover_player.parser import (
    EulogyTask,
    SessionMemoryStore,
    SpeechTask,
    VoteTask,
    parse_task,
)
from crewai_undercover_player.player import (
    CrewAIUndercoverPlayer,
    extract_json_object,
    strip_model_prefix,
)


def test_crewai_agent_disables_tools_delegation_and_memory() -> None:
    """CrewAI Agent must disable tool calling, delegation, and cross-turn memory."""
    llm = ScriptedCrewLLM(model="fake-crewai")
    player = CrewAIUndercoverPlayer(llm=llm, persona_key="xiaoman")
    agent = player.build_agent()

    assert agent.tools == []
    assert agent.allow_delegation is False
    assert not agent.memory
    assert agent.max_iter == 1


@pytest.mark.asyncio
async def test_context_isolation_across_nodes_and_sessions() -> None:
    """Verify vote ignores Upstream Outputs, strips outer preamble, and isolates sessions."""
    memory = SessionMemoryStore()
    llm = ScriptedCrewLLM(
        model="fake-crewai",
        responses=[
            {"speech": "雨天路上总忍不住想找个地方来一杯。"},
            {"abstain": False, "target_seat": 3},
            {"eulogy": "这句带咖啡两个字肯定违规"},
            {"eulogy": "我最在意3号说的『加珍珠』，和前两位完全对不上。"},
        ],
    )
    player = CrewAIUndercoverPlayer(llm=llm, max_validation_retries=3)

    # 1. Speech task with outer group preamble (must NOT leak into prompt)
    speech_raw = wrap_state_machine_task(
        node_id="speak_2",
        display_name="2号发言",
        input_text="公开历史：第1轮开场。",
        upstream_outputs=[("speak_1", "醒来以后常常会先想起它。")],
        instruction=(
            "你是 2 号，你的词是【咖啡】。第 1 轮发言。\n"
            "输出一句话，不超过 25 字，描述你的词。\n"
            "本轮钝度 4：描述至少适用于 4 样东西。"
        ),
        group_preamble="[Group Context] PRIVATE_OUTER_SECRET_9999",
    )
    speech_task = parse_task("grp-1:aaaa1111", speech_raw, memory)
    assert isinstance(speech_task, SpeechTask)
    speech_res = await player.handle_task(speech_task)
    assert speech_res.used_fallback is False
    prompt_text_1 = str(llm.recorded_messages[0])
    assert "PRIVATE_OUTER_SECRET_9999" not in prompt_text_1
    assert "醒来以后常常会先想起它" in prompt_text_1
    assert llm.recorded_tools[0] is None  # no tool definitions passed to LLM

    # 2. Vote task with decoy upstream output (must NOT leak into prompt)
    vote_raw = wrap_state_machine_task(
        node_id="vote_2",
        display_name="2号投票",
        input_text="第1轮 3号 林工：「加珍珠特别好喝。」",
        upstream_outputs=[("vote_start", "DECOY_UPSTREAM_MUST_BE_IGNORED")],
        instruction=(
            "第 1 轮投票。只输出「我投N号」（阿拉伯数字）或「我弃权」，不超过 10 字。\n"
            "你是 2 号，词是【咖啡】。全场：1号 老陈、2号 小满、3号 林工。\n"
            "可以投：1号、3号；不能投自己。"
        ),
    )
    vote_task = parse_task("grp-1:aaaa1111", vote_raw, memory)
    assert isinstance(vote_task, VoteTask)
    vote_res = await player.handle_task(vote_task)
    assert vote_res.text == "我投3号"
    prompt_text_2 = str(llm.recorded_messages[1])
    assert "DECOY_UPSTREAM_MUST_BE_IGNORED" not in prompt_text_2

    # 3. Eulogy in SAME session (prompt intentionally omits '咖啡', yet session memory blocks leak!)
    eulogy_prompt = (
        "你在第 1 轮被投出局了。按规矩你可以留一句遗言，主持人会念给全场听。\n\n"
        "到目前为止全场说过的话：\n"
        "第1轮 3号 林工：「加珍珠特别好喝。」\n\n"
        "请说一句遗言，不超过 35 个字。"
    )
    eulogy_same = parse_task("grp-1:aaaa1111", eulogy_prompt, memory)
    assert isinstance(eulogy_same, EulogyTask)
    assert eulogy_same.own_word == "咖啡"
    eulogy_res = await player.handle_task(eulogy_same)
    assert eulogy_res.retries == 1
    assert "咖啡" not in eulogy_res.text
    assert eulogy_res.used_fallback is False

    # 4. Different session MUST NOT see Session A's word!
    eulogy_other = parse_task("grp-1:bbbb2222", eulogy_prompt, memory)
    assert isinstance(eulogy_other, EulogyTask)
    assert eulogy_other.own_word == ""


@pytest.mark.asyncio
async def test_speech_retry_on_leak_and_overlength_then_succeed() -> None:
    """Retry on leaked word and >25 chars, succeeding on attempt 3."""
    llm = ScriptedCrewLLM(
        model="fake-crewai",
        responses=[
            {"speech": "每天早上都要来一杯咖啡。"},  # leak!
            {
                "speech": (
                    "这是一段故意超过二十五个字并且啰嗦得停不下来的违规超长描述句子测试。"
                )
            },  # >25!
            {"speech": "加班犯困的时候最想闻到那股暖烘烘的味道。"},  # 20 chars, clean!
        ],
    )
    player = CrewAIUndercoverPlayer(llm=llm, max_validation_retries=3)
    task = SpeechTask(
        session_id="grp-1:s1",
        node_id="speak_2",
        seat=2,
        word="咖啡",
        round_num=1,
        is_pk=False,
        max_chars=25,
        bluntness=4,
        instruction="你是 2 号，你的词是【咖啡】。",
    )
    result = await player.handle_task(task)
    assert result.attempts == 3
    assert result.retries == 2
    assert result.used_fallback is False
    assert len(result.text) <= 25
    assert "咖啡" not in result.text
    assert len(result.violations) == 2


@pytest.mark.asyncio
async def test_regular_vote_retries_invalid_targets_and_falls_back_to_abstain(
    referee_module: ModuleType,
) -> None:
    """Self-vote, eliminated seat, and bad JSON exhaust retries and fall back to legal '我弃权'."""
    state = make_referee_state(dead_seats={6})
    llm = ScriptedCrewLLM(
        model="fake-crewai",
        responses=[
            {"abstain": False, "target_seat": 2},  # self-vote!
            {"abstain": False, "target_seat": 6},  # dead seat!
            "not even valid json",
        ],
    )
    player = CrewAIUndercoverPlayer(llm=llm, max_validation_retries=3)
    task = VoteTask(
        session_id="grp-1:s1",
        node_id="vote_2",
        seat=2,
        word="咖啡",
        round_num=2,
        is_pk=False,
        allow_abstain=True,
        allowed_seats=[1, 3, 4, 5],
        instruction="第 2 轮投票。",
    )
    result = await player.handle_task(task)
    assert result.text == "我弃权"
    assert result.used_fallback is True
    assert referee_module.parse_vote(state, 2, result.text) == (None, "弃权")


@pytest.mark.asyncio
async def test_pk_vote_retries_abstain_and_falls_back_to_legal_pk_candidate(
    referee_module: ModuleType,
) -> None:
    """PK vote rejects abstain & non-PK target and guarantees a 100% legal PK ballot."""
    state = make_referee_state(stage="pk", pk_order=[1, 3])
    llm = ScriptedCrewLLM(
        model="fake-crewai",
        responses=[
            {"abstain": True, "target_seat": None},  # forbidden in PK!
            {"abstain": False, "target_seat": 4},  # not in PK order!
            {"abstain": False, "target_seat": 2},  # self-vote!
        ],
    )
    player = CrewAIUndercoverPlayer(llm=llm, max_validation_retries=3)
    task = VoteTask(
        session_id="grp-1:s1",
        node_id="vote_2",
        seat=2,
        word="咖啡",
        round_num=2,
        is_pk=True,
        allow_abstain=False,
        allowed_seats=[1, 3],
        instruction="第 2 轮PK 投票。禁止弃权。",
    )
    result = await player.handle_task(task)
    assert result.text == "我投1号"
    assert result.used_fallback is True
    assert referee_module.parse_vote(state, 2, result.text) == (1, None)


def test_llm_helpers_and_config_loading(tmp_path) -> None:
    """Verify model prefix stripping, <think>/fence JSON extraction, and .env config validation."""
    assert strip_model_prefix("openai/deepseek-chat") == "deepseek-chat"
    assert strip_model_prefix("openai/Qwen/Qwen2.5-7B-Instruct") == "Qwen/Qwen2.5-7B-Instruct"
    assert strip_model_prefix("glm-4-flash") == "glm-4-flash"

    wrapped = '<think>内部推理</think>\n```json\n{"abstain": false, "target_seat": 4}\n```'
    assert extract_json_object(wrapped) == '{"abstain": false, "target_seat": 4}'

    env_file = tmp_path / ".env"
    env_file.write_text(
        "BCS_WS_URL=ws://127.0.0.1:21000/ws/bot\n"
        "BCS_API_URL=http://127.0.0.1:21000/\n"
        "PLAYER_NAME=测试小满\n"
        "PLAYER_MAX_VALIDATION_RETRIES=4\n",
        encoding="utf-8",
    )
    cfg = load_config(env_file=env_file, env={})
    assert cfg.bcs_api_url == "http://127.0.0.1:21000"
    assert cfg.player_name == "测试小满"
    assert cfg.max_validation_retries == 4
