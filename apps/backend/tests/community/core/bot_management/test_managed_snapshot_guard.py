from functools import partial

import pytest

from agentclaw.community.core.bot_management.snapshot_guard import (
    ManagedSnapshotConflictError,
    template_snapshot_hash,
    validate_snapshot_write,
    detail_snapshot_fields,
)
from agentclaw.community.core.repository.implementations.bot.template import (
    TemplateRepository,
)
from tests.community.core.bot_management.managed_bot_support import Database, seed


def test_conditional_write_rejects_stale_snapshot_and_keeps_newer_record():
    db = Database()
    seed(db)
    repository = TemplateRepository(db)
    old = repository.get_by_bot_id('bot')['ext']
    candidate = {**old, 'template_version_id': 8}
    guard = partial(validate_snapshot_write, candidate=candidate, expected_hash=template_snapshot_hash(old))
    repository.update_by_bot_id('bot', {'ext': {**old, 'template_version_id': 9}})
    with pytest.raises(ManagedSnapshotConflictError):
        repository.update_by_bot_id('bot', {'ext': candidate}, validator=guard)
    assert repository.get_by_bot_id('bot')['ext']['template_version_id'] == 9


@pytest.mark.parametrize('version', [9, '9', 9.0, '9.0'])
def test_even_matching_hash_cannot_downgrade_or_change_template_scope(version):
    current = {'template_key': 'coding', 'template_version_id': version}
    for candidate in [{'template_key': 'coding', 'template_version_id': 4}, {'template_key': 'other', 'template_version_id': 10}]:
        with pytest.raises(ManagedSnapshotConflictError):
            validate_snapshot_write(current, candidate=candidate, expected_hash=template_snapshot_hash(current))


def test_guard_allows_same_version_policy_refresh_and_hash_is_key_order_independent():
    current = {'template_key': 'coding', 'template_version_id': 9}
    assert template_snapshot_hash(current) == template_snapshot_hash(dict(reversed(list(current.items()))))
    validate_snapshot_write(current, candidate={**current, 'envs': {'DOMAIN_POLICY': 'new'}}, expected_hash=template_snapshot_hash(current))


def test_same_version_concurrent_form_change_is_protected_from_stale_merge():
    old = {'template_key': 'coding', 'template_version_id': 7, 'envs': {'CUSTOM': 'old'}}
    current = {**old, 'envs': {'CUSTOM': 'new'}}
    candidate = {**old, 'envs': {'CUSTOM': 'old', 'DOMAIN_POLICY': 'published'}}
    with pytest.raises(ManagedSnapshotConflictError):
        validate_snapshot_write(current, candidate=candidate, expected_hash=template_snapshot_hash(old))


def test_ordinary_restart_uses_server_revision_and_only_allows_its_own_initial_identity():
    current = {'image': 'custom', 'ratio': 1.0}
    revision = detail_snapshot_fields(current)['template_config_hash']
    assert revision == template_snapshot_hash(current)
    assert 'template_config_hash' not in detail_snapshot_fields(None)
    candidate = {'template_key': 'personalCoding', 'template_version_id': 2, 'template_uid': 'uid',
                 'legacy_template_migration': {'version': 1}}
    validate_snapshot_write(current, candidate=candidate, expected_hash=revision, initial_coding_key='personalCoding')
    for saved, key in [(current, None), (current, 'applicationCoding'), ({**current, 'cwd': '/changed'}, 'personalCoding')]:
        with pytest.raises(ManagedSnapshotConflictError):
            validate_snapshot_write(saved, candidate=candidate, expected_hash=revision, initial_coding_key=key)
