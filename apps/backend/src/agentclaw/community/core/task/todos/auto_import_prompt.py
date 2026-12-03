"""Bot-visible runtime context for one automatic Todo import scan."""

from __future__ import annotations

from datetime import datetime


BBS_TODO_AUTO_IMPORT_RELATIVE_SKILL_MD_PATH = (
    "/workspace/skills/skills-repo/infra/avernet/"
    "bbs-todo-auto-import/SKILL.md"
)
_BBS_TODO_AUTO_IMPORT_WORKSPACE_ROOTS = {
    "openclaw": "/home/admin/.openclaw",
    "claude_code": "/home/admin/.claude_code",
    "aicoding": "/home/admin/.aicoding",
    "hermes": "/home/admin/.harness",
}


def bbs_todo_auto_import_skill_md_path(runtime_engine: str) -> str:
    """Return the Bot-visible automatic-import Skill for one runtime engine."""

    root = _BBS_TODO_AUTO_IMPORT_WORKSPACE_ROOTS.get(runtime_engine)
    if root is None:
        raise ValueError(
            "bbs-todo-auto-import Skill layout is not implemented for "
            f"runtime engine: {runtime_engine!r}"
        )
    return root + BBS_TODO_AUTO_IMPORT_RELATIVE_SKILL_MD_PATH


def format_todo_auto_import_instruction(
    *,
    backend_url: str,
    rule_id: str,
    rule_name: str,
    source_container_ids: tuple[str, ...],
    filter_text: str,
    timeout_secs: int,
    starting_cursor: datetime | None,
    scan_cutoff: datetime,
    skill_md_path: str,
) -> str:
    """Build dynamic scan context consumed by ``bbs-todo-auto-import``."""

    containers = "、".join(source_container_ids)
    cursor = starting_cursor.isoformat() if starting_cursor is not None else "无"
    return "\n".join(
        [
            "[TODO-AUTO-IMPORT]",
            "执行前必须先读取并加载 bbs-todo-auto-import Skill：",
            skill_md_path,
            "如果 Skill 不存在或无法读取，必须明确报告并停止本轮扫描，"
            "不得绕过 Skill 自行执行。",
            "",
            f"后端地址：{backend_url.rstrip('/')}",
            f"规则 ID：{rule_id}",
            f"自动化名称：{rule_name}",
            "来源系统：Dima",
            f"扫描范围：{containers}",
            f"筛选条件：{filter_text}",
            f"执行超时：{timeout_secs} 秒",
            f"增量起点：{cursor}",
            f"本轮截止水位：{scan_cutoff.isoformat()}",
        ]
    )


__all__ = [
    "bbs_todo_auto_import_skill_md_path",
    "format_todo_auto_import_instruction",
]
