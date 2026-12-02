"""协作者授权全量收敛推送的挂载测试。

挂载点在 ``on_collaboration_changed`` —— 全部协作者写入口（add/update/
remove/add_editor/remove_editor/leave）的统一后置回调，覆盖面因此由
回调的既有测试保证，这里只测 accs 推送本身的契约与 best-effort。
"""
from unittest.mock import MagicMock

from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
    CollaboratorService,
)


def _service(accs: MagicMock | None = None) -> CollaboratorService:
    svc = CollaboratorService.__new__(CollaboratorService)
    svc._accs_registry = accs
    return svc


def test_pushes_the_full_roster_to_accs():
    accs = MagicMock()
    _service(accs)._sync_collaborators_to_accs(
        bot_id="app-1",
        owner_workno="u1",
        collaborators=[("u2", "admin"), ("u3", "member")],
    )
    accs.sync_grants.assert_called_once_with(
        bot_id="app-1",
        owner_workno="u1",
        collaborators=[("u2", "admin"), ("u3", "member")],
    )


def test_failure_never_propagates_to_the_business_result():
    accs = MagicMock()
    accs.sync_grants.side_effect = RuntimeError("accs down")
    _service(accs)._sync_collaborators_to_accs(
        bot_id="app-1", owner_workno="u1", collaborators=[],
    )


def test_missing_client_is_a_silent_noop():
    _service()._sync_collaborators_to_accs(
        bot_id="app-1", owner_workno="u1", collaborators=[("u2", "member")],
    )
