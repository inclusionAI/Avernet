"""New selection contract shared by production, local and test profiles."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from agentclaw.community.core.bot_management.errors import BotLookupAmbiguousError
from agentclaw.community.core.notify.selection import NotifyBotSelection
from agentclaw.community.utils.env_utils import get_current_env


@pytest.fixture
def selection():
    bots, bindings = MagicMock(), MagicMock()
    bindings.get_by_ids.side_effect = lambda ids: [
        SimpleNamespace(
            id=i, status='ACTIVE', env=get_current_env(),
            entity_type='staff', device_id=f'device-{i}', device_props={},
        )
        for i in ids
    ]
    lister = NotifyBotSelection(bots, bindings)
    return lister, bots, bindings


def rows(count):
    return [
        dict(
            id=i, bot_id=f'b-{i}', owner_id='owner',
            active_engine='aicoding', binding_id=i + 1,
        )
        for i in range(count)
    ]


def test_complete_total_and_page_are_static(selection):
    lister, bots, bindings = selection
    bots.list_for_bot_pagination.return_value = rows(105)
    page = lister.select_bot_page('actor', 21, 5)
    assert page.total == 105
    assert [t.bot_id for t in page.targets] == [f'b-{i}' for i in range(100, 105)]
    assert lister.select_bot_page('actor', 22, 5).targets == []
    bots.list_for_bot_pagination.assert_called_with('actor')
    assert bindings.get_by_ids.call_count == 2
    bindings.get_active_by_bot_and_owner.assert_not_called()


def test_single_is_exact_authorized_and_ineligible_is_empty(selection):
    lister, bots, bindings = selection
    bots.list_for_bot_pagination.return_value = rows(1)
    assert lister.select_bot('actor', 'b-0', 'owner')[0].owner_id == 'owner'
    bots.list_for_bot_pagination.assert_called_once_with('actor', bot_id='b-0', owner_id='owner')
    bindings.reset_mock()
    bots.list_for_bot_pagination.return_value = [dict(rows(1)[0], active_engine='openclaw')]
    assert lister.select_bot('actor', 'b-0', 'owner') == []
    bindings.get_by_ids.assert_not_called()
    bots.list_for_bot_pagination.return_value = []
    with pytest.raises(PermissionError):
        lister.select_bot('actor', 'b-0')


def test_ambiguous_single_and_same_owner_default_rejected(selection):
    lister, bots, _ = selection
    bots.list_for_bot_pagination.return_value = [dict(b, bot_id='default') for b in rows(2)]
    with pytest.raises(BotLookupAmbiguousError):
        lister.select_bot('actor', 'default')
    with pytest.raises(BotLookupAmbiguousError):
        lister.select_bot_page('actor', 1, 5)


def test_ineligible_namesake_is_filtered_before_ambiguity(selection):
    lister, bots, bindings = selection
    bots.list_for_bot_pagination.return_value = [
        dict(rows(1)[0], bot_id='default', binding_id=1),
        dict(
            id=1, bot_id='default', owner_id='owner',
            active_engine='openclaw', binding_id=2,
        ),
    ]

    page = lister.select_bot_page('actor', 1, 5)
    assert page.total == 1
    assert [target.bot_id for target in page.targets] == ['default']
    assert [
        target.bot_id
        for target in lister.select_bot('actor', 'default', 'owner')
    ] == ['default']
    bindings.get_by_ids.assert_called()


def test_supported_namesake_without_binding_does_not_poison_page(selection):
    lister, bots, bindings = selection
    bots.list_for_bot_pagination.return_value = [
        dict(rows(1)[0], bot_id='default', binding_id=1),
        dict(rows(1)[0], id=1, bot_id='default', binding_id=2),
    ]
    bindings.get_by_ids.side_effect = lambda ids: [
        SimpleNamespace(
            id=i, status='ACTIVE' if i == 1 else 'RELEASED',
            env=get_current_env(), entity_type='staff',
            device_id=f'device-{i}', device_props={},
        )
        for i in ids
    ]

    page = lister.select_bot_page('actor', 1, 5)

    assert page.total == 1
    assert [target.bot_id for target in page.targets] == ['default']


def test_distinct_owner_defaults_and_static_failures(selection):
    lister, bots, bindings = selection
    bots.list_for_bot_pagination.return_value = [dict(b, bot_id='default', owner_id=f'o-{b["id"]}') for b in rows(2)]
    assert lister.select_bot_page('actor', 1, 5).total == 2
    bindings.get_by_ids.side_effect = lambda ids: [
        SimpleNamespace(
            id=i, status='RELEASED', env=get_current_env(),
            entity_type='staff', device_id=f'device-{i}', device_props={},
        )
        for i in ids
    ]
    assert lister.select_bot_page('actor', 1, 5).total == 0
    bindings.get_by_ids.side_effect = RuntimeError('metadata unavailable')
    with pytest.raises(RuntimeError, match='metadata unavailable'):
        lister.select_bot_page('actor', 1, 5)


@pytest.mark.parametrize('module_path,class_name', [
    ('agentclaw.community.di.modules.devices_module', 'DevicesModule'),
    ('agentclaw.community.di.modules.infrastructure.test.devices', 'TestDevicesModule'),
    ('agentclaw.community.di.modules.infrastructure.singlebox.devices', 'SingleboxDevicesModule'),
])
def test_independent_selection_injects_without_changing_legacy_lister(module_path, class_name):
    from importlib import import_module
    from injector import Injector
    from agentclaw.community.core.notify.protocol import NotifyBotLister
    from agentclaw.community.core.repository.protocols.bot import BotRepository, CollaboratorRepositoryProtocol
    from agentclaw.community.core.repository.protocols.devices import DeviceBindingRepository

    bots, bindings = MagicMock(), MagicMock()
    bots.list_for_bot_pagination.return_value = rows(1)
    bindings.get_by_ids.side_effect = lambda ids: [
        SimpleNamespace(
            id=i, status='ACTIVE', env=get_current_env(),
            entity_type='staff', device_id=f'device-{i}', device_props={},
        )
        for i in ids
    ]
    injector = Injector([getattr(import_module(module_path), class_name)()])
    injector.binder.bind(BotRepository, to=bots)
    injector.binder.bind(DeviceBindingRepository, to=bindings)
    injector.binder.bind(CollaboratorRepositoryProtocol, to=MagicMock())
    legacy = injector.get(NotifyBotLister)
    assert not hasattr(legacy, 'select_bot_page')
    assert not hasattr(legacy, 'select_bot')
    selector = injector.get(NotifyBotSelection)
    # Construction and DI resolution must not enumerate or probe anything.
    bots.list_for_bot_pagination.assert_not_called()
    bindings.get_by_ids.assert_not_called()
    assert selector.select_bot_page('actor', 1, 5).total == 1
    bindings.get_by_ids.assert_called_once_with([1])
    bindings.get_active_by_bot_and_owner.assert_not_called()
