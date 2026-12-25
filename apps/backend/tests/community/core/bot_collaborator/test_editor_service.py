"""Focused policy tests for the public bot-first Editors service methods."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import Mock

from tests.community.bot_address_fakes import support_legacy_locator
import pytest

from agentclaw.community.core.bot_collaborator.errors import (
    CannotRemoveSelfError,
    CollaboratorNotFoundError,
    CollaboratorSpaceMembershipError,
    InvalidCollaboratorRoleError,
    PermissionDeniedError,
)
from agentclaw.community.core.bot_collaborator.models import (
    CollaboratorRecord,
    CollaboratorRole,
    PermissionLevel,
)
from agentclaw.community.core.bot_collaborator.services.collaborator_service import (
    CollaboratorService,
)
from agentclaw.community.core.bot_collaborator.manager_sync.dispatcher import (
    DisabledBotManagerSync,
)
from agentclaw.community.core.spaces.errors import SpaceAccessDeniedError
from agentclaw.community.core.spaces.models import SpaceType


OWNER = "owner-1"
ADMIN = "admin-1"
MEMBER = "member-1"


def _bot(**overrides):
    return {
        "id": 10,
        "bot_id": "bot-1",
        "owner_id": OWNER,
        "bot_type": "service",
        "space_id": None,
        **overrides,
    }


def _record(**overrides) -> CollaboratorRecord:
    now = datetime(2026, 8, 19, 10, 0, 0)
    values = {
        "id": 7,
        "bot_pk": 10,
        "bot_id": "bot-1",
        "owner_id": OWNER,
        "user_id": MEMBER,
        "role": CollaboratorRole.MEMBER,
        "operator_id": OWNER,
        "env": "dev",
        "gmt_create": now,
        "gmt_modified": now,
        **overrides,
    }
    return CollaboratorRecord(**values)


@pytest.fixture
def dependencies():
    collaborator_repo = Mock()
    collaborator_repo.get_by_bot_and_user.return_value = None
    bot_repo = support_legacy_locator(Mock())
    bot_repo.get_by_id_and_owner.return_value = _bot()
    space_access = Mock()
    service = CollaboratorService(
        collaborator_repo=collaborator_repo,
        bot_repo=bot_repo,
        passport_plugin=Mock(),
        credentials_admins_writer=Mock(),
        space_access_service=space_access,
        manager_sync=DisabledBotManagerSync(),
    )
    service.on_collaboration_changed = Mock()
    return service, collaborator_repo, bot_repo, space_access


def test_add_editor_rejects_an_unknown_role(dependencies):
    service, collaborator_repo, _, _ = dependencies

    with pytest.raises(InvalidCollaboratorRoleError):
        service.add_editor("bot-1", OWNER, MEMBER, OWNER, role="super-admin", env="dev")

    collaborator_repo.insert.assert_not_called()


def test_add_editor_requires_live_team_space_membership(dependencies):
    service, collaborator_repo, bot_repo, space_access = dependencies
    bot_repo.get_by_id_and_owner.return_value = _bot(space_id="spc-team")
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    space_access.require_space_member.side_effect = SpaceAccessDeniedError(
        "membership required"
    )

    with pytest.raises(CollaboratorSpaceMembershipError):
        service.add_editor("bot-1", OWNER, MEMBER, OWNER, env="dev")

    collaborator_repo.insert.assert_not_called()


def test_unsupported_bot_is_masked_until_after_actor_authorization(dependencies):
    """A caller with no relation must not learn the Bot's type from the failure.

    ``list_editors`` authorizes before it asks ``require_capability`` whether the
    Bot supports member management, so a stranger gets ``PermissionDeniedError``
    rather than ``BotNotServiceTypeError``. Order matters: the reverse would let
    anyone probe a Bot's type by asking for its editors.

    This test was briefly rewritten to assert only the ``Check`` rows, on the
    grounds that the service no longer authorized. It does again — the bars were
    restored after #1366 round 5 — so the ordering is assertable here once more,
    which is the right place for it.
    """
    service, collaborator_repo, bot_repo, _ = dependencies
    bot_repo.get_by_id_and_owner.return_value = _bot(bot_type="personal")
    collaborator_repo.get_user_role.return_value = None

    with pytest.raises(PermissionDeniedError):
        service.list_editors("bot-1", OWNER, "stranger", env="dev")


def test_the_service_itself_refuses_below_each_editor_bar(dependencies):
    """The bars, driven through the service with no seam in front of it.

    That is the position a second adapter or a background consumer would be in,
    and it is why these refusals are not redundant with the ``Check`` rows: an
    HTTP table cannot be the only home of collaboration policy (``AGENTS.md`` —
    delivery adapters do not own domain policy).

    ``add_editor`` is covered too, though it was never actually exposed: it
    delegates to ``add_collaborator``, which checks ADMIN itself.
    """
    service, collaborator_repo, _, _ = dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.MEMBER
    collaborator_repo.get_by_id.return_value = _record(user_id="someone-else")

    # ADMIN-barred: a MEMBER may not add, change or remove another editor.
    with pytest.raises(PermissionDeniedError):
        service.add_editor("bot-1", OWNER, "new-user", MEMBER, env="dev")
    with pytest.raises(PermissionDeniedError):
        service.update_editor(
            "bot-1", OWNER, 7, MEMBER, CollaboratorRole.ADMIN, env="dev"
        )
    with pytest.raises(PermissionDeniedError):
        service.remove_editor("bot-1", OWNER, 7, MEMBER, env="dev")
    collaborator_repo.update.assert_not_called()
    collaborator_repo.delete.assert_not_called()

    # MEMBER-barred: a caller with no relation may not read the roster or leave.
    collaborator_repo.get_user_role.return_value = None
    with pytest.raises(PermissionDeniedError):
        service.list_editors("bot-1", OWNER, "stranger", env="dev")
    with pytest.raises(PermissionDeniedError):
        service.leave_editors("bot-1", OWNER, "stranger", env="dev")


def test_the_five_editor_rows_declare_the_same_bars():
    """And the seam declares them too, so it can refuse first on /openapi/v1.

    The service test above and this one cover different halves — a service that
    refuses with no row would leave the public surface unguarded until the
    handler ran, and a row with no service refusal is what round 5 flagged.
    """
    from agentclaw.community.adapters.http.openapi_v1.authorization import (
        AUTHORIZATION,
        Check,
    )

    admin = {
        ("POST", "/openapi/v1/bots/{bot_id}/editors"),
        ("PATCH", "/openapi/v1/bots/{bot_id}/editors/{editor_id}"),
        ("DELETE", "/openapi/v1/bots/{bot_id}/editors/{editor_id}"),
    }
    member = {
        ("GET", "/openapi/v1/bots/{bot_id}/editors"),
        ("DELETE", "/openapi/v1/bots/{bot_id}/editors/me"),
    }
    for key in admin:
        rule = AUTHORIZATION[key]
        assert isinstance(rule, Check) and rule.level is PermissionLevel.ADMIN, (
            f"{key[0]} {key[1]} moved off the ADMIN bar the service enforces"
        )
    for key in member:
        rule = AUTHORIZATION[key]
        assert isinstance(rule, Check) and rule.level is PermissionLevel.MEMBER, (
            f"{key[0]} {key[1]} is not the member-level operation it was; "
            "leaving is the one editor action whose caller is not an admin, and "
            "a bar that drifted upward would trap a member on the Bot"
        )


@pytest.mark.parametrize(
    "record_override",
    [
        {"bot_pk": 999},
        {"bot_id": "other-bot"},
        {"env": "pre"},
    ],
)
def test_update_editor_masks_cross_scope_record_ids(dependencies, record_override):
    service, collaborator_repo, _, _ = dependencies
    collaborator_repo.get_by_id.return_value = _record(**record_override)

    with pytest.raises(CollaboratorNotFoundError):
        service.update_editor(
            "bot-1", OWNER, 7, OWNER, CollaboratorRole.ADMIN, env="dev"
        )

    collaborator_repo.update.assert_not_called()


def test_update_editor_changes_only_role_and_operator(dependencies):
    service, collaborator_repo, _, _ = dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.ADMIN
    record = _record()
    updated = _record(role=CollaboratorRole.ADMIN, operator_id=ADMIN)
    collaborator_repo.get_by_id.return_value = record
    collaborator_repo.update.return_value = updated

    result = service.update_editor(
        "bot-1", OWNER, 7, ADMIN, CollaboratorRole.ADMIN, env="dev"
    )

    assert result is updated
    collaborator_repo.update.assert_called_once_with(
        7, {"operator_id": ADMIN, "role": CollaboratorRole.ADMIN.value}
    )
    service.on_collaboration_changed.assert_called_once_with("bot-1", OWNER, "dev")


@pytest.fixture
def team_space_dependencies(dependencies):
    """A capabilities-False Team Space Bot plus its resolved Team Space.

    工单放行之后（PR #2115）,这类 bot 获批的编辑授权必须能被公开 Editors
    API 管理和撤销,不能在 list/remove/leave/add 上被引擎能力闸门挡死。
    """
    service, collaborator_repo, bot_repo, space_access = dependencies
    bot_repo.get_by_id_and_owner.return_value = _bot(
        bot_type="personal",
        active_engine="openclaw",
        template_type=None,
        space_id="spc-team",
    )
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    return service, collaborator_repo, bot_repo, space_access


def test_team_space_bot_lists_editors_without_engine_capability(
    team_space_dependencies,
):
    service, collaborator_repo, _, _ = team_space_dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.MEMBER
    collaborator_repo.list_by_bot.return_value = [_record()]

    records = service.list_editors("bot-1", OWNER, MEMBER, env="dev")

    assert records == [_record()]


def test_team_space_owner_adds_editor_without_engine_capability(
    team_space_dependencies,
):
    record = _record(user_id="editor-9")
    service, collaborator_repo, _, _ = team_space_dependencies
    collaborator_repo.insert.return_value = record

    result = service.add_editor("bot-1", OWNER, "editor-9", OWNER, env="dev")

    assert result is record
    collaborator_repo.insert.assert_called_once()


def test_team_space_owner_removes_editor_without_engine_capability(
    team_space_dependencies,
):
    service, collaborator_repo, _, _ = team_space_dependencies
    collaborator_repo.get_by_id.return_value = _record(user_id=MEMBER)
    collaborator_repo.delete.return_value = True

    assert service.remove_editor("bot-1", OWNER, 7, OWNER, env="dev") is True

    collaborator_repo.delete.assert_called_once_with(7)
    service.on_collaboration_changed.assert_called_once_with("bot-1", OWNER, "dev")


def test_team_space_editor_leaves_without_engine_capability(
    team_space_dependencies,
):
    service, collaborator_repo, _, _ = team_space_dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.MEMBER
    collaborator_repo.get_by_bot_and_user.return_value = _record(user_id=MEMBER)
    collaborator_repo.delete.return_value = True

    assert service.leave_editors("bot-1", OWNER, MEMBER, env="dev") is True

    collaborator_repo.delete.assert_called_once_with(7)


def test_non_owner_admin_must_leave_instead_of_removing_self(dependencies):
    service, collaborator_repo, _, _ = dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.ADMIN
    collaborator_repo.get_by_id.return_value = _record(user_id=ADMIN)

    with pytest.raises(CannotRemoveSelfError):
        service.remove_editor("bot-1", OWNER, 7, ADMIN, env="dev")

    collaborator_repo.delete.assert_not_called()


def test_removed_team_editor_has_no_operable_permission(dependencies):
    service, collaborator_repo, _, space_access = dependencies
    bot = _bot(space_id="22")
    collaborator_repo.get_user_role.return_value = CollaboratorRole.ADMIN
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    space_access.require_space_member.side_effect = SpaceAccessDeniedError(
        "membership required"
    )

    level = service.get_operable_permission_level(
        bot=bot, user_id=ADMIN, env="dev"
    )

    assert level is PermissionLevel.NONE


def test_removed_team_bot_owner_keeps_owner_permission(dependencies):
    service, collaborator_repo, _, space_access = dependencies

    level = service.get_operable_permission_level(
        bot=_bot(space_id="22"), user_id=OWNER, env="dev"
    )

    assert level is PermissionLevel.OWNER
    collaborator_repo.get_user_role.assert_not_called()
    space_access.require_space_reference.assert_not_called()


def test_personal_space_editor_keeps_editor_permission(dependencies):
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.get_user_role.return_value = CollaboratorRole.MEMBER

    level = service.get_operable_permission_level(
        bot=_bot(space_id=None), user_id=MEMBER, env="dev"
    )

    assert level is PermissionLevel.MEMBER
    space_access.require_space_reference.assert_not_called()


def test_batch_operable_permissions_reads_roles_once_and_caches_space_membership(
    dependencies,
):
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.list_by_user.return_value = [
        _record(bot_pk=11, bot_id="bot-2", user_id=ADMIN),
        _record(bot_pk=12, bot_id="bot-3", user_id=ADMIN),
    ]
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )

    levels = service.get_operable_permission_levels(
        bots=[
            _bot(id=10, bot_id="bot-1", owner_id=ADMIN, space_id="22"),
            _bot(id=11, bot_id="bot-2", space_id="22"),
            _bot(id=12, bot_id="bot-3", space_id="22"),
        ],
        user_id=ADMIN,
        env="dev",
    )

    assert levels == {
        10: PermissionLevel.OWNER,
        11: PermissionLevel.MEMBER,
        12: PermissionLevel.MEMBER,
    }
    collaborator_repo.list_by_user.assert_called_once_with(ADMIN, "dev")
    collaborator_repo.get_user_role.assert_not_called()
    space_access.require_space_reference.assert_called_once_with(space_ref="22")
    space_access.require_space_member.assert_called_once_with(
        space_id=22, user_id=ADMIN
    )


# ── the space-derived MEMBER grant ──────────────────────────────────────────


def test_space_member_without_editor_row_reads_at_member(dependencies):
    """A member of the bot's Space works at MEMBER with no collaborator row.

    The Bot assigned to a Space is under that Space's collaboration contract,
    so Space membership alone answers the read bar. Granted at exactly what
    an explicit MEMBER row gives — ADMIN faces stay out of reach.
    """
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.get_user_role.return_value = None
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    space_access.get_space_role.return_value = Mock(value="MEMBER")

    level = service.get_operable_permission_level(
        bot=_bot(space_id="22"), user_id=MEMBER, env="dev"
    )

    assert level is PermissionLevel.MEMBER
    space_access.get_space_role.assert_called_once_with(
        space_id=22, user_id=MEMBER
    )


def test_space_non_member_without_editor_row_gets_nothing(dependencies):
    """Membership is the grant's only source: no role row, no access."""
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.get_user_role.return_value = None
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    space_access.get_space_role.return_value = None

    level = service.get_operable_permission_level(
        bot=_bot(space_id="22"), user_id=MEMBER, env="dev"
    )

    assert level is PermissionLevel.NONE


def test_unassigned_space_grants_nothing(dependencies):
    """A bot with no Space — or only its owner's personal one — has no
    Space anyone could be a member of, so the grant is never consulted."""
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.get_user_role.return_value = None

    for space_id in (None, "personal:owner-1"):
        assert (
            service.get_operable_permission_level(
                bot=_bot(space_id=space_id), user_id=MEMBER, env="dev"
            )
            is PermissionLevel.NONE
        )

    space_access.require_space_reference.assert_not_called()
    space_access.get_space_role.assert_not_called()


def test_batch_grants_space_members_their_page_members(dependencies):
    """The inventory page shows a Space member their Space's row-less Bots.

    The per-page cache pays each Space read once, the grant's probe and the
    COSEC revocation recheck included.
    """
    service, collaborator_repo, _, space_access = dependencies
    collaborator_repo.list_by_user.return_value = []
    space_access.require_space_reference.return_value = Mock(
        id=22, space_type=SpaceType.TEAM
    )
    space_access.get_space_role.return_value = Mock(value="MEMBER")

    levels = service.get_operable_permission_levels(
        bots=[
            _bot(id=31, bot_id="bot-9", space_id="22"),
            _bot(id=32, bot_id="bot-10", space_id="22"),
        ],
        user_id=MEMBER,
        env="dev",
    )

    assert levels == {31: PermissionLevel.MEMBER, 32: PermissionLevel.MEMBER}
    collaborator_repo.list_by_user.assert_called_once_with(MEMBER, "dev")
    assert space_access.require_space_reference.call_count == 1
    assert space_access.get_space_role.call_count == 1


def test_editor_mutation_accepts_historical_owner_snapshot(dependencies):
    service, collaborator_repo, _, _ = dependencies
    collaborator_repo.get_by_id.return_value = _record(owner_id="previous-owner")
    service.update_editor("bot-1", OWNER, 7, OWNER, CollaboratorRole.ADMIN, env="dev")
    collaborator_repo.update.assert_called_once()


def test_owner_can_read_historical_personal_roster_without_member_management_capability(dependencies):
    service, collaborator_repo, bot_repo, _ = dependencies
    bot_repo.get_by_id_and_owner.return_value = _bot(bot_type="personal")
    collaborator_repo.list_by_bot.return_value = [_record()]

    assert service.list_editors("bot-1", OWNER, OWNER, env="dev") == [_record()]
    collaborator_repo.list_by_bot.assert_called_once_with(
        bot_id="bot-1", owner_id=OWNER, env="dev", role=None
    )
