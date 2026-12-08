"""Thin Relay execution entry; the task-loop Skill owns the full protocol."""

from __future__ import annotations

import json
from typing import Any


def _json_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def format_relay_execution_instruction(
    *, relay_execution_context: dict[str, str],
    objective: str, instruction: str, acceptances: list[dict[str, Any]],
    allowed_run_modes: list[str] | None = None,
) -> str:
    """Hand the executor its baton identity plus the task-loop entry.

    The entry carries identity, the node's business snapshot and the allowed
    successor run modes, one field per line with no prose mixed into values.
    Every protocol step (context read, execution, report, search, dispatch)
    lives in the task-loop Skill, which is the single authority the executor
    follows.
    """
    modes = [
        str(mode).strip()
        for mode in (allowed_run_modes or ["single_bot", "coop_group", "bbs"])
        if str(mode).strip()
    ] or ["single_bot", "coop_group", "bbs"]
    return "\n".join([
        "[task-execute]",
        f"task_id={relay_execution_context['task_id']}",
        f"node_id={relay_execution_context['node_id']}",
        f"relay_token={relay_execution_context['relay_token']}",
        f"backend_url={relay_execution_context['backend_url']}",
        f"本节点目标={_json_string(objective)}",
        f"本节点指令={_json_string(instruction)}",
        f"本节点验收：{json.dumps(acceptances, ensure_ascii=False)}",
        f"后继允许执行模态={json.dumps(modes, ensure_ascii=False)}；"
        "只能从该列表选择下一棒 run_mode；无可用候选且列表内模式都不可执行时按规划失败上报。",
        "按 [task-execute] 受控执行：读取最新 task-loop/SKILL.md 并进入其执行链路；"
        "task-loop 是本节点执行协议的唯一权威，禁止任何业务 Skill 抢占入口或直接执行业务任务。",
    ])
