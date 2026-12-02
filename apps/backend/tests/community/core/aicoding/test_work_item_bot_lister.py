"""Tests for the work-items Coding-bot lister."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

from agentclaw.community.core.aicoding.work_item_bots import (
    RepositoryWorkItemsBotLister,
    is_coding_session_list_bot,
    WorkItemsBotTarget,
)


def _lister(bot_repository=None, collaborator_repository=None, publish_repository=None):
    return RepositoryWorkItemsBotLister(
        bot_repository=MagicMock() if bot_repository is None else bot_repository,
        collaborator_repository=MagicMock()
        if collaborator_repository is None
        else collaborator_repository,
        publish_repository=MagicMock()
        if publish_repository is None
        else publish_repository,
    )


def test_coding_session_list_predicate_matches_the_frontend_coding_scope():
    assert is_coding_session_list_bot(
        {"active_engine": "aicoding", "template_type": "personalCoding"}
    )
    assert is_coding_session_list_bot(
        {
            "active_engine": "claude_code",
            "template_type": "applicationCoding",
        }
    )
    assert is_coding_session_list_bot(
        {
            "active_engine": "claude_code",
            "template_type": "architect",
            "template_config": {"capabilities": {"aix": True}},
        }
    )
    assert is_coding_session_list_bot(
        {"active_engine": "claude_code", "template_type": "architect"}
    )
    assert is_coding_session_list_bot(
        {
            "active_engine": "claude_code",
            "template_type": "architect",
            "template_config": {"name": "architect"},
        }
    )
    assert not is_coding_session_list_bot(
        {"active_engine": "claude_code", "template_type": "normal"}
    )
    assert not is_coding_session_list_bot(
        {"active_engine": "claude_code", "template_type": "normalCC"}
    )
    assert not is_coding_session_list_bot(
        {
            "active_engine": "claude_code",
            "template_type": "architect",
            "template_config": {"capabilities": {}},
        }
    )


def test_owner_bots_are_enumerated_across_all_repository_pages():
    bot_repository = MagicMock()
    bot_repository.list_by_owner.side_effect = [
        (150, [{"active_engine": "aicoding", "bot_id": "bot-1"}] * 100),
        (150, [{"active_engine": "aicoding", "bot_id": "bot-2"}] * 50),
    ]
    collaborator_repository = MagicMock()
    collaborator_repository.list_by_user.return_value = []

    targets = _lister(bot_repository, collaborator_repository).list_bot_targets("u1")

    assert [target.bot_id for target in targets] == ["bot-1", "bot-2"]
    assert bot_repository.list_by_owner.call_count == 2
    collaborator_repository.list_by_user.assert_called_once_with(
        "u1", collaborator_repository.list_by_user.call_args[0][1]
    )


def test_collaborator_bots_are_batched_by_primary_key_and_deduped():
    bot_repository = MagicMock()
    bot_repository.list_by_owner.return_value = (
        1,
        [
            {
                "active_engine": "aicoding",
                "id": 10,
                "bot_id": "default",
                "bot_name": "My default",
                "binding_id": 20,
            }
        ],
    )
    collaborator_repository = MagicMock()
    collaborator_repository.list_by_user.return_value = [
        SimpleNamespace(
            bot_pk=20, bot_id="default", owner_id="u1"
        ),
        SimpleNamespace(
            bot_pk=30, bot_id="default", owner_id="other-owner"
        ),
    ]
    bot_repository.get_live_bots_by_pks.return_value = [
        {
            "id": 20,
            "active_engine": "aicoding",
            "bot_id": "default",
            "bot_name": "Shared default",
            "owner_id": "u1",
            "binding_id": 21,
        },
        {
            "id": 30,
            "active_engine": "aicoding",
            "bot_id": "default",
            "bot_name": "Other owner",
            "owner_id": "other-owner",
            "binding_id": 31,
        },
    ]
    publish_repository = MagicMock()
    publish_repository.list_by_source_bots.return_value = []

    targets = _lister(
        bot_repository, collaborator_repository, publish_repository
    ).list_bot_targets("u1")

    assert {
        (target.bot_id, target.owner_id, target.draft_binding_id)
        for target in targets
    } == {
        ("default", "other-owner", 31),
        ("default", "u1", 20),
    }
    bot_repository.get_live_bots_by_pks.assert_called_once_with([20, 30])
    bot_repository.get_by_id_and_owner.assert_not_called()


def _publish_record(
    *,
    publish_id: int,
    source_bot_pk: int,
    status: str,
    online_binding: int | None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=publish_id,
        source_bot_pk=source_bot_pk,
        status=status,
        gmt_modified=datetime(2026, 11, 30, 12, 0),
        gmt_create=datetime(2026, 11, 30, 11, 0),
        ext={"binding": {"online": online_binding}} if online_binding else {},
    )


def test_service_online_selection_uses_creation_order_like_the_single_bot_resolver():
    service = WorkItemsBotTarget(
        "service", "Service", "u1", bot_pk=101, bot_type="service"
    )
    publish_repository = MagicMock()
    publish_repository.list_by_source_bots.return_value = [
        _publish_record(
            publish_id=77,
            source_bot_pk=101,
            status="success",
            online_binding=87,
        ),
        _publish_record(
            publish_id=78,
            source_bot_pk=101,
            status="success",
            online_binding=88,
        ),
    ]

    targets = _lister(publish_repository=publish_repository).select_online_targets(
        [service]
    )

    selected = targets[0].online_target
    assert (selected.publish_id, selected.binding_id) == (78, 88)


def test_service_online_publications_are_selected_in_one_batch_read():
    personal = WorkItemsBotTarget("personal", "Personal", "u1", bot_pk=1)
    service = WorkItemsBotTarget(
        "service",
        "Service",
        "u1",
        bot_pk=101,
        bot_type="service",
        draft_binding_id=87,
    )
    publish_repository = MagicMock()
    publish_repository.list_by_source_bots.return_value = [
        _publish_record(
            publish_id=76,
            source_bot_pk=101,
            status="released",
            online_binding=None,
        ),
        _publish_record(
            publish_id=77,
            source_bot_pk=101,
            status="success",
            online_binding=88,
        ),
    ]

    targets = _lister(publish_repository=publish_repository).select_online_targets(
        [personal, service]
    )

    assert targets[0].online_target is None
    selected = targets[1].online_target
    assert (selected.publish_id, selected.binding_id) == (77, 88)
    publish_repository.list_by_source_bots.assert_called_once_with(
        [101],
        publish_repository.list_by_source_bots.call_args.args[1],
        resolve_artifacts=False,
    )


def test_service_without_online_publication_keeps_no_online_target():
    service = WorkItemsBotTarget(
        "service",
        "Service",
        "u1",
        bot_pk=101,
        bot_type="service",
        draft_binding_id=87,
    )
    publish_repository = MagicMock()
    publish_repository.list_by_source_bots.return_value = [
        _publish_record(
            publish_id=76,
            source_bot_pk=101,
            status="validating",
            online_binding=None,
        )
    ]

    targets = _lister(publish_repository=publish_repository).select_online_targets(
        [service]
    )

    assert len(targets) == 1
    assert targets[0].draft_binding_id == 87
    assert targets[0].online_target is None
