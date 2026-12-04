from __future__ import annotations

import pytest

from agentclaw.community.core.task.todos.auto_import_prompt import (
    bbs_todo_auto_import_skill_md_path,
)


@pytest.mark.parametrize(
    ("engine", "root"),
    [
        ("openclaw", "/home/admin/.openclaw"),
        ("claude_code", "/home/admin/.claude_code"),
        ("aicoding", "/home/admin/.aicoding"),
        ("hermes", "/home/admin/.harness"),
    ],
)
def test_skill_path_uses_runtime_specific_workspace(engine: str, root: str) -> None:
    assert bbs_todo_auto_import_skill_md_path(engine) == (
        f"{root}/workspace/skills/skills-repo/infra/avernet/"
        "bbs-todo-auto-import/SKILL.md"
    )


def test_skill_path_rejects_unknown_runtime() -> None:
    with pytest.raises(
        ValueError,
        match="not implemented for runtime engine: 'teclaw'",
    ):
        bbs_todo_auto_import_skill_md_path("teclaw")
