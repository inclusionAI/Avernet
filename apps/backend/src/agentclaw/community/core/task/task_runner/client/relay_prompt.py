"""Thin Relay execution entry; the task-loop Skill owns the full protocol."""

from __future__ import annotations

from collections.abc import Sequence
import json
from typing import Any


def _json_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def format_relay_execution_instruction(
    *, relay_execution_context: dict[str, str],
    objective: str, instruction: str, acceptances: list[dict[str, Any]],
    allowed_run_modes: list[str] | None = None,
    task_loop_candidate_paths: Sequence[str] | None = None,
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
    identity_lines = [
        f"{field}={relay_execution_context[field]}"
        for field in ("task_id", "node_id", "relay_token", "backend_url")
    ]
    candidate_paths = [
        str(path).strip()
        for path in (task_loop_candidate_paths or ())
        if str(path).strip()
    ]
    if candidate_paths:
        entry_line = (
            "按 [task-execute] 执行：检测到当前 Bot 尚未在技能列表中激活 task-loop，"
            f"请先按顺序检查以下路径是否存在并可读：{json.dumps(candidate_paths, ensure_ascii=False)}；"
            "若命中可读文件，则读取该 task-loop/SKILL.md 并按其执行链路完成上报与接力；"
            "若以上路径均不存在、不可读或受安全策略限制无法运行 task-loop，则直接按正常业务推理完成本节点目标并在此会话直接答复，不要因缺少 task-loop 报错或拒绝回答。"
        )
    else:
        entry_line = (
            "按 [task-execute] 受控执行：读取最新 task-loop/SKILL.md 并进入其执行链路；"
            "task-loop 是本节点执行协议的唯一权威，禁止任何业务 Skill 抢占入口或直接执行业务任务。"
        )
    return "\n".join([
        "[task-execute]",
        *identity_lines,
        f"本节点目标={_json_string(objective)}",
        f"本节点指令={_json_string(instruction)}",
        f"本节点验收：{json.dumps(acceptances, ensure_ascii=False)}",
        f"后继允许执行模态={json.dumps(modes, ensure_ascii=False)}；"
        "只能从该列表选择下一棒 run_mode；无可用候选且列表内模式都不可执行时按规划失败上报。",
        entry_line,
    ])
