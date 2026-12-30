"""Validate the scoped Bot strategy at the model boundary, without a host or network."""

from __future__ import annotations

import json
import re
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from avernet_evolution.core.evolution_strategy.local import StaticRevision
from avernet_evolution.strategy_sdk import ExitStatus

PLUGIN = Path(__file__).resolve().parents[3] / "examples/image-strategies/bot-goal-rsi"
TARGET = "persona/AGENTS.md"
APPEND = {"path": TARGET, "operation": "append", "content": "\nCheck facts.\n"}
REPLACE = {"path": TARGET, "operation": "replace", "match": "brief", "content": "precise"}
DECISION = {
    "should_change": True,
    "rationale": "Improve accuracy.",
    "findings": [],
    "evidence": [],
    "changes": [APPEND],
}


@pytest.fixture(scope="module")
def strategy():
    return SimpleNamespace(**runpy.run_path(str(PLUGIN / "bot_goal_strategy.py")))


def context(*replies: str, limit: int = 32, text: str = "Be brief."):
    calls = [SimpleNamespace(exit_status=ExitStatus.COMPLETED, text=reply) for reply in replies]
    return SimpleNamespace(
        params={"max_agent_calls": limit},
        parent=StaticRevision(id="base", seq="1", files={TARGET: text, "persona/SOUL.md": "out of scope"}),
        subagents=SimpleNamespace(run=AsyncMock(side_effect=calls)),
    )


async def decide(strategy, ctx):
    return await strategy._workspace_decision(ctx, "Improve accuracy.", [TARGET], [], [], None, [])


def test_format_examples_match_schema(strategy):
    schema = json.loads((PLUGIN / "output.schema.json").read_bytes())
    Draft202012Validator.check_schema(schema)
    examples = re.findall(r"```json\n(.*?)\n```", (PLUGIN / "OUTPUT_FORMAT.md").read_text(), re.DOTALL)
    assert len(examples) == 3
    for example in examples:
        assert strategy._parse_decision(example, Draft202012Validator(schema)) == json.loads(example)


@pytest.mark.parametrize("prefix", ["", "校验通过，正在读取文件。", "正在读取文件。\n"])
async def test_framed_final_reply_after_tool_progress(strategy, prefix):
    ctx = context(prefix + "RSI_FINAL_JSON=" + json.dumps(DECISION))
    decision, edits = await decide(strategy, ctx)
    assert decision == DECISION
    assert edits == {TARGET: ("Be brief." + APPEND["content"]).encode()}
    assert ctx.subagents.run.await_count == 1
    assert ctx.subagents.run.await_args.kwargs["prompt"].count("RSI_FINAL_JSON=") == 1


@pytest.mark.parametrize(
    "bad",
    [
        '{"changes":[{"path":"truncated...',
        json.dumps(DECISION)[:-2] + "`}",
        '{"should_change":false,"should_change":true,' + json.dumps(DECISION)[1:],
        "explanation " + json.dumps(DECISION),
        "工具输出{}RSI_FINAL_JSON=" + json.dumps(DECISION),
        "RSI_FINAL_JSON=RSI_FINAL_JSON=" + json.dumps(DECISION),
        "RSI_FINAL_JSON=" + json.dumps(DECISION) + "解释",
        "RSI_FINAL_JSON=" + json.dumps(DECISION)[:-1],
        "RSI_FINAL_JSON=" + json.dumps(DECISION) + json.dumps(DECISION),
        'RSI_FINAL_JSON={"should_change":true,' + json.dumps(DECISION)[1:],
        json.dumps(DECISION) + json.dumps(DECISION),
        json.dumps(DECISION | {"should_change": False}),
        json.dumps(DECISION | {"changes": []}),
        json.dumps(DECISION | {"changes": [{"path": TARGET, "content": "implicit overwrite"}]}),
        json.dumps(DECISION | {"changes": [APPEND | {"operation": "replace"}]}),
        json.dumps(DECISION | {"changes": [APPEND | {"match": "invalid"}]}),
        json.dumps(DECISION | {"changes": [APPEND | {"content": "\x00"}]}),
        json.dumps(DECISION | {"changes": [APPEND | {"content": "\ud800"}]}),
        json.dumps(DECISION | {"changes": [APPEND] * 33}),
        json.dumps(DECISION | {"evidence": "private value"}),
        json.dumps(DECISION | {"unknown": True}),
    ],
)
async def test_only_one_format_retry_and_no_partial_candidate(strategy, bad):
    ctx = context(bad, bad, json.dumps(DECISION))
    with pytest.raises(strategy._InvalidReply):
        await decide(strategy, ctx)
    assert ctx.subagents.run.await_count == 2
    correction = ctx.subagents.run.await_args.kwargs["prompt"]
    assert "上次输出格式有误" in correction and bad not in correction and "private value" not in correction
    assert await ctx.parent.read(TARGET) == b"Be brief."


async def test_single_call_budget_and_timeout(strategy):
    ctx = context("incomplete", limit=1)
    with pytest.raises(strategy._InvalidReply):
        await decide(strategy, ctx)
    assert ctx.subagents.run.await_count == 1
    ctx = context()
    ctx.subagents.run.side_effect = [SimpleNamespace(exit_status=ExitStatus.TIMEOUT)]
    with pytest.raises(RuntimeError, match="analysis failed"):
        await decide(strategy, ctx)
    assert ctx.subagents.run.await_count == 1


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ([APPEND | {"path": "persona/SOUL.md"}], "base"),
        ([APPEND | {"path": "../other"}], "base"),
        ([APPEND, APPEND], "base"),
        ([APPEND], "base" + APPEND["content"]),
        ([REPLACE], "not found"),
        ([REPLACE], "brief and brief"),
        ([REPLACE | {"match": "aa"}], "aaa"),
    ],
)
async def test_unsafe_or_ambiguous_edits_never_retry(strategy, changes, text):
    ctx = context(json.dumps(DECISION | {"changes": changes}), text=text)
    with pytest.raises(ValueError):
        await decide(strategy, ctx)
    assert ctx.subagents.run.await_count == 1
    assert await ctx.parent.read(TARGET) == text.encode()


async def test_no_change_and_nested_markdown(strategy):
    no_change = DECISION | {"should_change": False, "changes": []}
    ctx = context(json.dumps(no_change))
    assert await decide(strategy, ctx) == (no_change, {})
    assert ctx.subagents.run.await_count == 1
    body = '请核对\n```json\n{"nested": "brief"}\n```\n'
    replacement = DECISION | {"changes": [REPLACE]}
    ctx = context("```json\n" + json.dumps(replacement) + "\n```", text=body)
    _, edits = await decide(strategy, ctx)
    assert edits == {TARGET: body.replace("brief", "precise").encode()}


@pytest.mark.parametrize("count", [0, 1, 2, 3])
async def test_requested_format_budget(strategy, count):
    ctx = context(*(["invalid"] * count + [json.dumps(DECISION)]))
    ctx.params["output_retry_count"] = count
    decision, _ = await decide(strategy, ctx)
    assert decision == DECISION
    assert ctx.subagents.run.await_count == count + 1
