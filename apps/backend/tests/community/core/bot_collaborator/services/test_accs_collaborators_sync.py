"""协作者快照全量收敛推送的测试（R9 拆分后位于 accs_collaborator_push）。

挂载点在 ``on_collaboration_changed`` —— 全部协作者写入口（add/update/
remove/add_editor/remove_editor/leave）的统一后置回调，覆盖面因此由
回调的既有测试保证，这里只测推送本身的契约与 best-effort。
"""
from unittest.mock import MagicMock

from agentclaw.community.core.bot_collaborator.services.accs_collaborator_push import (
    push_collaborators_to_accs,
)


def test_pushes_the_full_roster_to_accs():
    accs = MagicMock()
    push_collaborators_to_accs(
        accs,
        bot_id="app-1",
        owner_workno="u1",
        collaborators=[("u2", "admin"), ("u3", "member")],
    )
    accs.sync_collaborators.assert_called_once_with(
        bot_id="app-1",
        owner_workno="u1",
        collaborators=[("u2", "admin"), ("u3", "member")],
    )


def test_failure_never_propagates_to_the_business_result():
    accs = MagicMock()
    accs.sync_collaborators.side_effect = RuntimeError("accs down")
    # 不抛 —— 业务提交已完成，欠账由结构化日志与对账收敛
    push_collaborators_to_accs(
        accs, bot_id="app-1", owner_workno="u1", collaborators=[],
    )


def test_missing_client_is_a_silent_noop():
    push_collaborators_to_accs(
        None, bot_id="app-1", owner_workno="u1", collaborators=[("u2", "member")],
    )
